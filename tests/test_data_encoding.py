from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"


def test_every_data_file_is_utf8():
    bad = []
    for path in sorted(DATA.rglob("*")):
        if path.is_file():
            try:
                path.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                bad.append(f"{path.relative_to(DATA).as_posix()}: byte {exc.start}")
    assert not bad, bad
