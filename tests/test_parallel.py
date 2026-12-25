"""Several tracers run at once, so the shared helpers must survive threads."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from curagent import files, http
from curagent.assemble import assemble


@pytest.mark.parametrize("module", [files, http])
def test_threads_can_write_one_file_at_the_same_time(module, tmp_path):
    path = tmp_path / "paper.json"
    texts = [str(n) * 20000 for n in range(8)]

    def write(text):
        for _ in range(20):
            module.atomic_write(path, text)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(write, texts))
    assert path.read_text(encoding="utf-8") in texts
    assert [item.name for item in tmp_path.iterdir()] == ["paper.json"]


def test_threads_split_sentences_like_a_serial_run():
    def paper(n):
        text = " ".join(f"Tracer {n} bound to protein {k}. It was blocked in Fig. {k}." for k in range(60))
        return [s.text for s in assemble(f"PMC{n}", None, None, "test", [("results", text)]).sentences]

    serial = [paper(n) for n in range(12)]
    with ThreadPoolExecutor(6) as pool:
        assert list(pool.map(paper, range(12))) == serial
