"""``python -m durable_analyst`` is the service entrypoint (delegates to the API runner)."""

from durable_analyst.api.__main__ import main

if __name__ == "__main__":
    main()
