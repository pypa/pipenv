Fix ``download_file()`` in ``pipenv/utils/internet.py`` writing a 0-byte file.
The streaming response was closed before its body was read, so the
destination file was left empty. The response is now consumed chunk by chunk
and closed only after the download completes.
