// probe: the one binary used inside the cluster.
//
//	probe serve    --port 8080                 backend: answers every HTTP request with its hostname
//	probe program  --ip IP --port 80           dial a ClusterIP that does not work yet, report when it starts working
//	probe connect  --n 3000 < targets          TCP handshake time to random targets, one at a time
//	probe rate     --duration 15s < targets    new connection + HTTP GET per request, N workers, requests per second
//	probe hold     --ip IP --duration 120s     one keep-alive connection, a request every interval, log every failure
//	                                           (--fresh: a new connection for every request instead)
//	probe affinity --ip IP --n 60              new connection per request, count which backend answered
//
// Targets on stdin are "ip:port" lines. All times are Unix nanoseconds from the
// shared host clock (kind nodes are containers on one kernel), so the caller can
// compare them with its own timestamps.
package main

import (
	"bufio"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math/rand"
	"net"
	"net/http"
	"os"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: probe serve|program|connect|rate|hold|affinity [flags]")
		os.Exit(2)
	}
	cmd, args := os.Args[1], os.Args[2:]
	switch cmd {
	case "serve":
		serve(args)
	case "program":
		program(args)
	case "connect":
		connect(args)
	case "rate":
		rate(args)
	case "hold":
		hold(args)
	case "affinity":
		affinity(args)
	default:
		fmt.Fprintln(os.Stderr, "unknown command", cmd)
		os.Exit(2)
	}
}

func emit(v any) {
	b, _ := json.Marshal(v)
	fmt.Println(string(b))
}

func serve(args []string) {
	fs := flag.NewFlagSet("serve", flag.ExitOnError)
	port := fs.Int("port", 8080, "listen port")
	fs.Parse(args)
	host, _ := os.Hostname()
	http.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		io.WriteString(w, host+"\n")
	})
	srv := &http.Server{Addr: fmt.Sprintf(":%d", *port), ReadHeaderTimeout: 5 * time.Second}
	if err := srv.ListenAndServe(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

// program starts a new dial every interval until one succeeds. Each dial uses a new
// source port, so a SYN sent before the rules existed cannot hold up a later one.
// It reports the start time of the first dial that succeeded: the rules were in
// place at that moment, so (start - caller's T0) is an upper bound on programming
// latency with a resolution of one interval.
func program(args []string) {
	fs := flag.NewFlagSet("program", flag.ExitOnError)
	ip := fs.String("ip", "", "ClusterIP")
	port := fs.Int("port", 80, "port")
	interval := fs.Duration("interval", 5*time.Millisecond, "time between dial starts")
	dialTimeout := fs.Duration("dial-timeout", 300*time.Millisecond, "per-dial timeout")
	max := fs.Duration("max", 180*time.Second, "give up after")
	fs.Parse(args)
	addr := net.JoinHostPort(*ip, fmt.Sprint(*port))
	type hit struct{ start, done int64 }
	won := make(chan hit, 1)
	var attempts, refused, timeouts int64
	emit(map[string]any{"event": "ready", "ns": time.Now().UnixNano()})
	deadline := time.Now().Add(*max)
	tick := time.NewTicker(*interval)
	defer tick.Stop()
	for time.Now().Before(deadline) {
		select {
		case h := <-won:
			emit(map[string]any{"event": "ok", "start_ns": h.start, "done_ns": h.done,
				"attempts": atomic.LoadInt64(&attempts), "refused": atomic.LoadInt64(&refused),
				"timeouts": atomic.LoadInt64(&timeouts)})
			return
		case <-tick.C:
			atomic.AddInt64(&attempts, 1)
			go func() {
				start := time.Now().UnixNano()
				c, err := net.DialTimeout("tcp", addr, *dialTimeout)
				if err != nil {
					if strings.Contains(err.Error(), "refused") {
						atomic.AddInt64(&refused, 1)
					} else {
						atomic.AddInt64(&timeouts, 1)
					}
					return
				}
				done := time.Now().UnixNano()
				c.Close()
				select {
				case won <- hit{start, done}:
				default:
				}
			}()
		}
	}
	emit(map[string]any{"event": "timeout", "attempts": attempts})
	os.Exit(1)
}

func readTargets() []string {
	var t []string
	sc := bufio.NewScanner(os.Stdin)
	for sc.Scan() {
		if s := strings.TrimSpace(sc.Text()); s != "" {
			t = append(t, s)
		}
	}
	if len(t) == 0 {
		fmt.Fprintln(os.Stderr, "no targets on stdin")
		os.Exit(2)
	}
	return t
}

// connect: one handshake at a time to a random target, closed right away.
// Samples are microseconds; errors are counted, never timed.
func connect(args []string) {
	fs := flag.NewFlagSet("connect", flag.ExitOnError)
	n := fs.Int("n", 3000, "samples")
	seed := fs.Int64("seed", 1, "rng seed")
	warmup := fs.Int("warmup", 200, "unrecorded dials first")
	fs.Parse(args)
	targets := readTargets()
	rng := rand.New(rand.NewSource(*seed))
	d := net.Dialer{Timeout: 2 * time.Second}
	samples := make([]int64, 0, *n)
	errs := 0
	kinds := map[string]int{}
	for i := 0; i < *warmup+*n; i++ {
		addr := targets[rng.Intn(len(targets))]
		t0 := time.Now()
		c, err := d.Dial("tcp", addr)
		el := time.Since(t0)
		if err != nil {
			if i >= *warmup {
				errs++
				e := err.Error()
				kinds[e[strings.LastIndex(e, ":")+1:]]++
			}
			continue
		}
		c.Close()
		if i >= *warmup {
			samples = append(samples, el.Microseconds())
		}
	}
	emit(map[string]any{"samples_us": samples, "errors": errs, "error_kinds": kinds, "targets": len(targets)})
}

func rate(args []string) {
	fs := flag.NewFlagSet("rate", flag.ExitOnError)
	dur := fs.Duration("duration", 15*time.Second, "how long")
	conc := fs.Int("concurrency", 16, "workers")
	seed := fs.Int64("seed", 1, "rng seed")
	fs.Parse(args)
	targets := readTargets()
	var ok, errs int64
	var mu sync.Mutex
	kinds := map[string]int{}
	stop := time.Now().Add(*dur)
	var wg sync.WaitGroup
	for w := 0; w < *conc; w++ {
		wg.Add(1)
		go func(w int) {
			defer wg.Done()
			rng := rand.New(rand.NewSource(*seed + int64(w)))
			tr := &http.Transport{DisableKeepAlives: true}
			cl := &http.Client{Transport: tr, Timeout: 2 * time.Second}
			for time.Now().Before(stop) {
				resp, err := cl.Get("http://" + targets[rng.Intn(len(targets))] + "/")
				if err != nil {
					atomic.AddInt64(&errs, 1)
					e := err.Error()
					mu.Lock()
					kinds[e[strings.LastIndex(e, ":")+1:]]++
					mu.Unlock()
					continue
				}
				io.Copy(io.Discard, resp.Body)
				resp.Body.Close()
				if resp.StatusCode == 200 {
					atomic.AddInt64(&ok, 1)
				} else {
					atomic.AddInt64(&errs, 1)
				}
			}
		}(w)
	}
	wg.Wait()
	emit(map[string]any{"ok": ok, "errors": errs, "error_kinds": kinds, "seconds": dur.Seconds(),
		"rps": float64(ok) / dur.Seconds(), "concurrency": *conc, "targets": len(targets)})
}

// hold keeps one TCP connection open and sends a request on it every interval.
// On any error it records the error, opens a new connection and carries on.
func hold(args []string) {
	fs := flag.NewFlagSet("hold", flag.ExitOnError)
	ip := fs.String("ip", "", "ClusterIP")
	port := fs.Int("port", 80, "port")
	interval := fs.Duration("interval", 200*time.Millisecond, "between requests")
	dur := fs.Duration("duration", 120*time.Second, "how long")
	fresh := fs.Bool("fresh", false, "new connection for every request")
	fs.Parse(args)
	addr := net.JoinHostPort(*ip, fmt.Sprint(*port))
	var conn net.Conn
	var rd *bufio.Reader
	conns, oks := 0, 0
	stop := time.Now().Add(*dur)
	for time.Now().Before(stop) {
		now := time.Now().UnixNano()
		if conn == nil {
			c, err := net.DialTimeout("tcp", addr, time.Second)
			if err != nil {
				emit(map[string]any{"event": "dial_error", "ns": now, "err": err.Error()})
				time.Sleep(*interval)
				continue
			}
			conn, rd = c, bufio.NewReader(c)
			conns++
			if !*fresh {
				emit(map[string]any{"event": "connected", "ns": now, "local": c.LocalAddr().String(), "n": conns})
			}
		}
		conn.SetDeadline(time.Now().Add(5 * time.Second))
		_, err := io.WriteString(conn, "GET / HTTP/1.1\r\nHost: x\r\n\r\n")
		var resp *http.Response
		if err == nil {
			resp, err = http.ReadResponse(rd, nil)
		}
		if err == nil {
			io.Copy(io.Discard, resp.Body)
			resp.Body.Close()
			oks++
			if *fresh {
				conn.Close()
				conn = nil
			}
		} else {
			emit(map[string]any{"event": "error", "ns": now, "err": err.Error(), "conn": conns})
			conn.Close()
			conn = nil
		}
		time.Sleep(*interval)
	}
	emit(map[string]any{"event": "end", "ns": time.Now().UnixNano(), "ok": oks, "connections": conns})
}

func affinity(args []string) {
	fs := flag.NewFlagSet("affinity", flag.ExitOnError)
	ip := fs.String("ip", "", "ClusterIP")
	port := fs.Int("port", 80, "port")
	n := fs.Int("n", 60, "requests")
	fs.Parse(args)
	tr := &http.Transport{DisableKeepAlives: true}
	cl := &http.Client{Transport: tr, Timeout: 2 * time.Second}
	counts := map[string]int{}
	errs := 0
	for i := 0; i < *n; i++ {
		resp, err := cl.Get(fmt.Sprintf("http://%s/", net.JoinHostPort(*ip, fmt.Sprint(*port))))
		if err != nil {
			errs++
			continue
		}
		b, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		counts[strings.TrimSpace(string(b))]++
	}
	keys := make([]string, 0, len(counts))
	for k := range counts {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	emit(map[string]any{"backends": counts, "distinct": len(keys), "errors": errs})
}
