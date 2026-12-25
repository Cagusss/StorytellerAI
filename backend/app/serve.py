"""Starts the server so that the app can end it by itself: python -m app.serve --port 8765"""
import argparse
import logging
import sys

import uvicorn

from .config import Config
from .main import create_app
from .storage import away


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")  # with the whole error, when something was caught
    config = Config()
    if config.problem:
        print(config.problem)
    app = away(config) if config.problem else create_app(config)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=parser.parse_args().port, access_log=False, timeout_graceful_shutdown=3))
    code = 0

    def leave(how: int) -> None:
        nonlocal code
        code, server.should_exit = how, True

    app.state.leave = leave
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    return code if server.started else 3


if __name__ == "__main__":
    sys.exit(main())
