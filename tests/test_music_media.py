from __future__ import annotations

import pytest


def test_plain_http_media_server_serves_tokens_with_byte_ranges(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import urllib.error
    import urllib.request

    from octapihub.infrastructure.music.media import MediaHttpServer, MediaRegistry

    song = tmp_path / "song.mp3"
    song.write_bytes(bytes(range(100)))
    registry = MediaRegistry(lambda: str(tmp_path))
    token = registry.register(str(song))
    server = MediaHttpServer(registry, host="127.0.0.1")
    server.start()
    try:
        base = f"http://127.0.0.1:{server.port}/media/"
        with urllib.request.urlopen(base + token) as full:
            assert full.read() == bytes(range(100))
            assert full.headers["Content-Type"] == "audio/mpeg"
        request = urllib.request.Request(base + token, headers={"Range": "bytes=10-19"})
        with urllib.request.urlopen(request) as part:
            assert part.status == 206
            assert part.read() == bytes(range(10, 20))
            assert part.headers["Content-Range"] == "bytes 10-19/100"
        with pytest.raises(urllib.error.HTTPError) as missing:
            urllib.request.urlopen(base + "nope")
        assert missing.value.code == 404
    finally:
        server.stop()
