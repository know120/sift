"""Enable running the CLI via `python -m cli`."""

from .main import main

if __name__ == "__main__":
    raise SystemExit(main())
