# Summary

Code stamp `a61795583b712db4`, rounds [1, 2]. Percentiles pool every round's samples; `a / b` columns are round 1 / round 2.

## Data plane: new TCP connection to a random ClusterIP (3,000 per round)

| Mode | Services | p50 us | p90 us | p99 us | p50 per round | pod IP p50 / p99 us | errors | HTTP req/s, 16 workers (per round) | rate errors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| iptables | 1,000 | 206 | 362 | 946 | 206 / 206 | 222 / 1,120 | 0 | 6,901 / 5,715 | 0 |
| iptables | 5,000 | 326 | 535 | 1,281 | 331 / 321 | 434 / 2,222 | 0 | 5,957 / 5,210 | 0 |
| iptables | 10,000 | 453 | 746 | 1,789 | 429 / 484 | 662 / 5,000 | 0 | 5,132 / 4,075 | 0 |
| ipvs | 1,000 | 195 | 348 | 773 | 189 / 202 | 178 / 1,037 | 0 | 4,752 / 6,021 | 8 |
| ipvs | 5,000 | 209 | 340 | 637 | 203 / 214 | 186 / 695 | 0 | 6,068 / 4,606 | 4 |
| ipvs | 10,000 | 279 | 731 | 5,807 | 284 / 274 | 235 / 3,133 | 0 | 5,090 / 4,324 | 15 |
| nftables | 1,000 | 174 | 341 | 1,004 | 188 / 162 | 162 / 700 | 0 | 7,658 / 7,587 | 0 |
| nftables | 5,000 | 184 | 437 | 3,076 | 175 / 194 | 175 / 1,651 | 0 | 5,759 / 5,389 | 0 |
| nftables | 10,000 | 184 | 429 | 2,268 | 182 / 187 | 171 / 1,780 | 0 | 7,041 / 6,632 | 0 |

Rate errors, ipvs at 1,000: {'context deadline exceeded (Client.Timeout exceeded while awaiting headers)': 8}

Rate errors, ipvs at 5,000: {'context deadline exceeded (Client.Timeout exceeded while awaiting headers)': 4}

Rate errors, ipvs at 10,000: {'context deadline exceeded (Client.Timeout exceeded while awaiting headers)': 15}

## Control plane: time from the API write until the ClusterIP answers

Endpoints = an existing Service gets its 3 endpoints (one change). New Service = EndpointSlice then Service (two changes). Sentinel = a new Service created right after the bulk add.

"empty Service programmed first" counts the endpoints trials in which an early dial was refused by the no-endpoints rule, i.e. the empty Service was already programmed when the endpoints were added.

| Mode | Services | endpoints idle: p50 ms | p90 ms | max ms | failed | empty Service programmed first | endpoints during churn: p50 ms | max ms | failed | new Service p50 ms | max ms | failed | sentinel ms | API write p50 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| iptables | 1,000 | 134 | 165 | 180 | 0/30 | 30/30 | 859 | 1,444 | 0/18 | 1,304 | 1,596 | 0/10 | 1,305 / 973 | 15.5 |
| iptables | 5,000 | 1,215 | 2,415 | 2,680 | 0/30 | 29/30 | 1,578 | 2,744 | 0/16 | 2,713 | 4,619 | 0/10 | 2,305 / 2,077 | 16.4 |
| iptables | 10,000 | 3,360 | 5,790 | 6,592 | 0/30 | 0/30 | 5,588 | 7,118 | 0/11 | 6,196 | 9,702 | 0/10 | 4,289 / 3,859 | 15.8 |
| ipvs | 1,000 | 232 | 395 | 464 | 0/30 | 30/30 | 624 | 959 | 0/18 | 696 | 935 | 0/10 | 1,974 / 1,635 | 16.1 |
| ipvs | 5,000 | 611 | 1,301 | 1,899 | 0/30 | 30/30 | 1,380 | 2,514 | 0/16 | 2,127 | 2,364 | 0/10 | 3,288 / 2,796 | 18.7 |
| ipvs | 10,000 | 2,727 | 4,955 | 8,307 | 0/30 | 23/30 | 2,580 | 4,575 | 0/15 | 4,262 | 6,839 | 0/10 | 10,828 / 7,458 | 15.7 |
| nftables | 1,000 | 60 | 71 | 225 | 0/30 | 30/30 | 335 | 399 | 0/20 | 1,092 | 1,122 | 0/10 | 414 / 434 | 16.5 |
| nftables | 5,000 | 231 | 273 | 309 | 0/30 | 30/30 | 532 | 1,533 | 0/19 | 1,440 | 1,621 | 0/10 | 1,063 / 1,712 | 15.8 |
| nftables | 10,000 | 517 | 646 | 1,552 | 0/30 | 30/30 | 1,124 | 2,447 | 0/17 | 1,919 | 2,342 | 0/10 | 3,769 / 2,305 | 14.9 |

## kube-proxy cost

CPU is the whole kube-proxy container (cgroup `cpu.stat`), which includes the iptables-restore, nft and ipset processes kube-proxy runs. "process share" is how much of the churn CPU kube-proxy's own `process_cpu_seconds_total` saw.

Churn windows ran 60 to 70 s (the last programming trial could overrun 60 s); sync counts are per minute and the sync histogram is the IPv4 proxier's only.

| Mode | Services | idle millicores | RSS MiB | container MiB | churn millicores | churn window s | slice updates/s | process share | IPv4 syncs per minute | sync p50 ms | sync p95 ms | CPU s for bulk add | bulk API s | patch errors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| iptables | 1,000 | 0 / 1 | 58 / 59 | 36 / 37 | 165 / 163 | 64.5 / 64.3 | 19.5 / 19.9 | 0.33 / 0.33 | 50 / 50 | 197.1 / 195.9 | 422.4 / 422.4 | 2.0 / 2.2 | 6.6 / 7.9 | 0 |
| iptables | 5,000 | 1 / 0 | 106 / 114 | 121 / 129 | 515 / 565 | 64.7 / 65.4 | 18.6 / 19.9 | 0.21 / 0.25 | 31 / 28 | 803.3 / 872.7 | 2,406.4 / 2,508.8 | 17.3 / 24.1 | 33.4 / 48.9 | 0 |
| iptables | 10,000 | 0 / 9 | 178 / 171 | 238 / 231 | 798 / 842 | 69.2 / 62.6 | 20.0 / 17.6 | 0.14 / 0.17 | 15 / 13 | 3,208.5 / 3,242.7 | 6,451.2 / 6,758.4 | 51.1 / 60.2 | 63.6 / 75.1 | 0 |
| ipvs | 1,000 | 19 / 20 | 63 / 63 | 30 / 30 | 1,117 / 1,109 | 61.9 / 64.0 | 19.7 / 19.0 | 0.70 / 0.71 | 110 / 101 | 594.8 / 647.1 | 981.1 / 992.7 | 10.8 / 10.7 | 8.3 / 8.7 | 0 |
| ipvs | 5,000 | 61 / 80 | 103 / 103 | 73 / 71 | 1,287 / 1,288 | 62.2 / 60.2 | 19.9 / 19.9 | 0.87 / 0.87 | 40 / 36 | 1,536.0 / 1,600.0 | 1,996.8 / 3,174.4 | 46.2 / 62.8 | 40.4 / 58.4 | 0 |
| ipvs | 10,000 | 130 / 159 | 148 / 152 | 118 / 122 | 1,323 / 1,339 | 70.3 / 67.2 | 19.9 / 19.9 | 0.91 / 0.92 | 20 / 17 | 3,072.0 / 3,264.0 | 3,993.6 / 6,894.9 | 76.1 / 79.3 | 65.2 / 68.8 | 0 |
| nftables | 1,000 | 0 / 0 | 60 / 60 | 29 / 29 | 86 / 76 | 65.2 / 64.2 | 19.6 / 19.9 | 0.67 / 0.66 | 56 / 57 | 88.7 / 62.5 | 125.3 / 121.3 | 1.6 / 1.8 | 7.8 / 8.9 | 0 |
| nftables | 5,000 | 0 / 1 | 106 / 106 | 81 / 81 | 286 / 293 | 68.2 / 62.2 | 19.9 / 20.0 | 0.70 / 0.70 | 46 / 45 | 357.2 / 378.3 | 496.5 / 498.6 | 13.6 / 16.0 | 40.5 / 47.1 | 0 |
| nftables | 10,000 | 0 / 0 | 158 / 156 | 140 / 138 | 483 / 510 | 62.1 / 66.4 | 20.0 / 18.7 | 0.64 / 0.64 | 36 / 33 | 768.0 / 775.5 | 998.4 / 1,100.8 | 39.5 / 40.8 | 65.6 / 67.0 | 0 |

## What kube-proxy wrote on the worker (round 1)

| Mode | Services | iptables rules | of them KUBE-* | nft rules | nft set/map elements | IPVS virtual servers | IPVS real servers | ipset entries | kube-ipvs0 addresses | same in every round |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| iptables | 1,000 | 11,073 | 11,063 | - | - | 0 | 0 | 0 | 0 | yes |
| iptables | 5,000 | 55,403 | 55,393 | - | - | 0 | 0 | 0 | 0 | yes |
| iptables | 10,000 | 110,722 | 110,712 | - | - | 0 | 0 | 0 | 0 | yes |
| ipvs | 1,000 | 42 | 32 | - | - | 1,005 | 3,010 | 2,018 | 1,003 | yes |
| ipvs | 5,000 | 42 | 32 | - | - | 5,035 | 15,102 | 10,078 | 5,033 | no |
| ipvs | 10,000 | 42 | 32 | - | - | 10,064 | 30,187 | 20,136 | 10,062 | yes |
| nftables | 1,000 | 13 | 3 | 1,027 | 2,019 | 0 | 0 | 0 | 0 | yes |
| nftables | 5,000 | 13 | 3 | 5,058 | 10,081 | 0 | 0 | 0 | 0 | yes |
| nftables | 10,000 | 13 | 3 | 10,089 | 20,143 | 0 | 0 | 0 | 0 | no |
