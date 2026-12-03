# Smoke run: ipvs -> nftables -> ipvs with 200 Services (2026-12-03, 13:46 UTC)

Made with the first version of `scripts/40-migrate.py` (`--services 200 --gate-test`):
probes for 100 s after the switch, a 1 s request deadline on the keep-alive connection, no
same-mode restart controls. Quoted in the post only for the size of the switch outage at
200 Services (new connections failed from 1.8 to 3.0 s; the keep-alive connection broke).
