"""Verify that source pins govern candidate selection and both lock formats."""

from pathlib import Path

from tests.parity.sources import Index, digest


def test_index_problem_details(pipenv_instance_file_pypi, tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    class BlockedIndex(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(403)
            self.send_header("Content-Type", "application/problem+json")
            self.end_headers()
            self.wfile.write(b'{"title":"Blocked by policy","detail":"Contact IT"}')

    with ThreadingHTTPServer(("127.0.0.1", 0), BlockedIndex) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            blocked = (
                '[[source]]\nname="blocked"\nverify_ssl=false\n'
                f'url="http://127.0.0.1:{server.server_port}/simple"\n'
            )
            local = Index(tmp_path)
            with pipenv_instance_file_pypi() as project:
                project.pipfile_path.write_text(
                    blocked + '[packages]\nshared = "*"\n', encoding="utf-8"
                )
                result = project.pipenv("lock --backend pure-python")
                assert result.returncode != 0
                assert "Blocked by policy" in result.stderr
                assert "Contact IT" in result.stderr
                assert "typo?" not in result.stderr

                local.wheel("shared", "1.0")
                project.pipfile_path.write_text(
                    blocked + local.source + '[packages]\nshared = "*"\n',
                    encoding="utf-8",
                )
                result = project.pipenv("lock --backend pure-python")
                assert result.returncode == 0, result.stderr
                assert "Blocked by policy" not in result.stderr
                assert "Contact IT" not in result.stderr
        finally:
            server.shutdown()
            thread.join()


def test_private_pin_with_extras(pipenv_instance_file_pypi, tmp_path):
    public = Index(tmp_path, "public")
    private = Index(tmp_path, "private")
    public.wheel("shared", "2.0")
    public.wheel("shared", "1.0")
    wheel = private.wheel("shared", "1.0", extras=["feature"])
    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.write_text(
            public.source
            + private.source
            + '[packages]\nshared = {version="*", extras=["feature"], index="private"}\n'
            "[pipenv]\nuse_pylock = true\n",
            encoding="utf-8",
        )
        result = project.pipenv("lock --resolver pure-python")
        assert result.returncode == 0, result.stderr
        entry = project.lockfile["default"]["shared"]
        assert entry["index"] == "private"
        assert entry["version"] == "==1.0"
        assert entry["hashes"] == [digest(wheel)]
        pylock = (Path(project.path) / "pylock.toml").read_text(encoding="utf-8")
        assert wheel.as_uri() in pylock
        assert public.url + "/shared/" not in pylock
