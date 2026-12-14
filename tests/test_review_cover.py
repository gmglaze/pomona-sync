"""The review sheet and an import's row in Activity show the same cover (decided 13 Dec 2026). Kylie Minogue, Fever
XXV: its songs carry no cover and a .jpg sits beside them; the row (imports.cover) showed it and the sheet
(jobs/album._cover) showed none."""

import base64
from types import SimpleNamespace

from pomona import imports, library
from pomona.jobs import album
from tests.sim.media import jpeg


def _prep(covers):
    return SimpleNamespace(rows=[{"path": p} for p in covers], files=SimpleNamespace(cover=lambda p: covers[p]))


def test_songs_without_a_cover_show_the_image_beside_them_in_the_sheet_and_the_row(tmp_path):
    (tmp_path / "cover.jpg").write_bytes(jpeg((300, 300)))
    sheet = album._cover(_prep({"01 Miss a Thing.mp3": None, "02 Love at First Sight.mp3": None}), tmp_path)
    assert sheet is not None and sheet.startswith("data:image/jpeg;base64,")
    row = imports.cover(tmp_path)
    assert row is not None and row[0] == (tmp_path / "cover.jpg").read_bytes()


def test_a_songs_own_cover_comes_before_the_image_beside_it(tmp_path):
    (tmp_path / "cover.jpg").write_bytes(jpeg((300, 300), colour=(0, 0, 200)))
    own = jpeg((300, 300), colour=(0, 200, 0))
    expected = library._thumb(own, 300)
    sheet = album._cover(_prep({"01 a.mp3": None, "02 b.mp3": own}), tmp_path)
    assert sheet == "data:image/jpeg;base64," + base64.b64encode(expected).decode()


def test_no_cover_anywhere_is_none(tmp_path):
    assert album._cover(_prep({"01 a.mp3": None}), tmp_path) is None
    assert imports.cover(tmp_path) is None
