"""Run the studio API (and the built React app) at http://127.0.0.1:8765.

    python -m api [--port 8765] [--reload]
"""

from __future__ import annotations

import argparse

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="YouTube AI Studio local API")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--reload", action="store_true", help="Restart when Python files change (development).")
    args = parser.parse_args()
    # Localhost only: the API can start renders and uploads, so it must never listen on the network.
    uvicorn.run(
        "api.server:create_app", factory=True, host="127.0.0.1", port=args.port, reload=args.reload, log_level="info"
    )


if __name__ == "__main__":
    main()
