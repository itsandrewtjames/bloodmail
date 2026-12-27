# Contributing to BloodMail

Start with the [build guide](bloodmail/README.md) and work in `bloodmail/`. Use a semantic branch name and Conventional Commits. Include a focused regression test for behavior changes.

Run `blood pkg fetch` and `./build-all` with Blood 0.0.19. The build checks and tests the staged Wayland app. Run `python3 cli/test_contract.py` for API changes. The full Linux regression suite is in `./tests/regression`. Use a private, disk-backed TMPDIR for builds and fixtures.

Use demo mail and isolated provider fixtures for tests and screenshots. Keep credentials, real messages and provider responses out of Git. Include the test commands and results with your change. Update the [workflow audit](bloodmail/PARITY.md) when support changes.
