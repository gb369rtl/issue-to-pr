# A pytest plugin that writes one JSON line per test phase to $ITP_REPORT_PATH.
#
# It is loaded into the repository's own Python, which may be old, so it uses
# only syntax and APIs available since Python 3.5 and pytest 3.
import json
import os

_PATH = os.environ.get("ITP_REPORT_PATH")
_TEXT_LIMIT = 4000


def _write(record):
    if not _PATH:
        return
    with open(_PATH, "a") as fh:
        fh.write(json.dumps(record) + "\n")


def _crash(report):
    longrepr = getattr(report, "longrepr", None)
    crash = getattr(longrepr, "reprcrash", None)
    if crash is not None:
        return getattr(crash, "message", None)
    if longrepr is None:
        return None
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2])
    text = str(longrepr).strip()
    return text.splitlines()[-1] if text else None


def _text(report):
    try:
        text = report.longreprtext
    except Exception:
        text = str(getattr(report, "longrepr", "") or "")
    return text[-_TEXT_LIMIT:]


def pytest_runtest_logreport(report):
    record = {
        "nodeid": report.nodeid,
        "when": report.when,
        "outcome": report.outcome,
        "duration": getattr(report, "duration", 0.0),
    }
    if hasattr(report, "wasxfail"):
        record["xfail"] = True
    if report.outcome != "passed":
        record["crash"] = _crash(report)
        record["text"] = _text(report)
    _write(record)


def pytest_collectreport(report):
    if report.outcome == "failed":
        _write(
            {
                "nodeid": report.nodeid,
                "when": "collect",
                "outcome": "failed",
                "crash": _crash(report),
                "text": _text(report),
            }
        )
