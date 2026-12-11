# HomeAutomation (HA)

A local-first FastAPI backend and Progressive Web App (PWA) for controlling home and bar hardware over the LAN, with authenticated remote access for mobile control.

## Planned Hardware Support
- **Air Conditioner:** Local control over ECHONET Lite (UDP 3610) via `pychonet`.
- **RGBCW Downlights:** Local control of an ordered 7-bulb L-shaped bar array via `tinytuya`.
- **Smart Plugs:** Local switch control, grouping, timers, and locked-on watchdog flags via `tinytuya`.

## Security Model
- Runs a single Python process exposing two separate HTTP ports:
  - **LAN-only port:** Not exposed externally; permits a restricted, passwordless `local` account for a wall-mounted tablet.
  - **External proxy port:** Placed behind a reverse proxy and tunnel; blocks `local` unconditionally and requires authenticated named accounts (Argon2id password hashing, admin role, and email password reset).
- Real secrets (`.env`), device keys (`devices.json`), live configuration (`config.yaml`), and databases (`data/`) are excluded via `.gitignore`.

## Quick Start
1. Create a virtual environment: `python3 -m venv venv`
2. Activate it: `source venv/bin/activate`
3. Install dependencies: `pip install -r requirements.txt`
4. Copy `.env.example` to `.env` and `config.example.yaml` to `config.yaml`, then fill in your local values.
