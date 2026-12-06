# Controlled Lark pilot archive

Loops 39 and 40 used these checkout tools. From the repository root, run the archived tests with fake transports.

```sh
PYTHONPATH=archive/lark-pilot:src:. python3 -m unittest discover -s archive/lark-pilot/pilot_tests
python3 archive/lark-pilot/controlled_lark_pilot.py --help
```

The [pilot runbook](../../docs/controlled-live-pilot.md) describes the commands and evidence format.
