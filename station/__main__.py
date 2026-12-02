import sys

if "run" in sys.argv[1:]:
    from station import update_guard   # before the rest, so an update that can't even start can be undone
    update_guard.on_start()

from station.cli import main  # noqa: E402

raise SystemExit(main())
