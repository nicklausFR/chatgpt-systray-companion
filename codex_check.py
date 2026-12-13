"""Vérification du binaire Codex et mise à jour du CLI."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from PySide6.QtCore import QObject, QProcess, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from ui_preferences import tr


NPM_REGISTRY = "https://registry.npmjs.org"
CODEX_RELEASES_URL = "https://api.github.com/repos/openai/codex/releases/latest"


@dataclass(frozen=True)
class CodexArchive:
    url: str
    integrity: str
    size: int


@dataclass(frozen=True)
class CodexRelease:
    version: str = ""
    archives: tuple[CodexArchive, ...] = ()
    size: int | None = None
    install_executable: str | None = None


def codex_version_key(version: str) -> tuple[int, int, int, bool] | None:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(-[\w.-]+)?(?:\+[\w.-]+)?", version)
    if not match:
        return None
    major, minor, patch, prerelease = match.groups()
    return int(major), int(minor), int(patch), prerelease is None


def codex_npm_backup_version(package: Path) -> tuple[int, int, int, bool] | None:
    if not re.fullmatch(r"\.codex-[A-Za-z0-9]{8}", package.name):
        return None
    try:
        manifest = json.loads((package / "package.json").read_text(encoding="utf-8"))
        if manifest.get("name") == "@openai/codex":
            return codex_version_key(manifest.get("version") or "")
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def codex_npm_prefix(executable: str) -> Path | None:
    for package in Path(executable).parents:
        if (tuple(part.lower() for part in package.parent.parts[-2:]) == ("node_modules", "@openai")
                and (package.name.lower() == "codex" or codex_npm_backup_version(package))):
            return package.parents[2]
    return None


def codex_update_command(executable: str, version: str) -> tuple[str, list[str]] | None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        return None
    prefix = codex_npm_prefix(executable)
    if prefix is None:
        return executable, ["update"]
    node = shutil.which("node.exe") or shutil.which("node")
    if not node and os.name == "nt":
        default_node = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "nodejs/node.exe"
        if default_node.is_file():
            node = str(default_node)
    if not node:
        return None
    npm_paths = (Path(node).parent, prefix)
    for path in npm_paths:
        npm = path / "node_modules/npm/bin/npm-cli.js"
        if npm.is_file():
            return node, [str(npm), "install", "--global", "--prefix", str(prefix),
                          f"--registry={NPM_REGISTRY}", "--include=optional", "--no-audit", "--no-fund",
                          "--no-update-notifier", f"@openai/codex@{version}"]
    return None


def _npm_archive_metadata(package: dict) -> tuple[str, str] | None:
    dist = package.get("dist")
    if not isinstance(dist, dict):
        return None
    url, integrity = dist.get("tarball"), dist.get("integrity")
    if (isinstance(url, str) and QUrl(url).scheme() == "https" and QUrl(url).host() == "registry.npmjs.org"
            and isinstance(integrity, str) and re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", integrity)):
        return url, integrity
    return None


class CodexUpdates(QObject):
    DOWNLOAD_BLOCK_SIZE = 8 * 1024 * 1024
    PARALLEL_DOWNLOADS = 4
    checked = Signal(str, str, object)
    download_progress = Signal(object, object)
    downloaded = Signal(bool)
    installed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._network = QNetworkAccessManager(self)
        self._reply: QNetworkReply | None = None
        self._requested: tuple[str, str, str | None] | None = None
        self._cancel_archive: Callable[[], None] | None = None
        self._download_dir: TemporaryDirectory | None = None
        self._archive_files: list[str] = []
        self._install_after_cache: tuple[str, list[str]] | None = None
        self.install_error = ""
        self._installer = QProcess(self)
        self._installer.setStandardOutputFile(QProcess.nullDevice())
        self._installer.setStandardErrorFile(QProcess.nullDevice())
        self._installer.finished.connect(self._install_finished)
        self._installer.errorOccurred.connect(self._install_error)
        self.installing = False

    def check(self, executable: str, version: str, *, install_executable: str | None = None) -> None:
        if self._requested == (executable, version, install_executable):
            return
        self.cancel_check()
        npm = codex_npm_prefix(install_executable or executable) is not None
        url = f"{NPM_REGISTRY}/@openai%2Fcodex/latest" if npm else CODEX_RELEASES_URL
        self._requested = executable, version, install_executable
        self._request_info(url, lambda reply: self._check_latest(reply, npm))

    def _request_info(self, url: str, finished: Callable, *, size_probe: bool = False, retry: bool = True) -> None:
        request = QNetworkRequest(QUrl(url))
        request.setRawHeader(b"Accept", b"*/*" if size_probe else b"application/json")
        request.setRawHeader(b"Accept-Encoding", b"identity")
        request.setRawHeader(b"User-Agent", b"chatgpt-systray-companion")
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.SameOriginRedirectPolicy)
        request.setTransferTimeout(8000)
        if size_probe:
            request.setRawHeader(b"Range", b"bytes=0-0")
        reply = self._reply = self._network.get(request)
        if size_probe:
            reply.setReadBufferSize(1)

            def read_probe():
                if reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) != 206:
                    reply.abort()
                else:
                    reply.readAll()

            reply.metaDataChanged.connect(read_probe)
            reply.readyRead.connect(read_probe)

        def receive():
            reply.deleteLater()
            if reply is self._reply:
                self._reply = None
                if retry and reply.error() in (QNetworkReply.TimeoutError, QNetworkReply.TemporaryNetworkFailureError,
                                               QNetworkReply.RemoteHostClosedError, QNetworkReply.OperationCanceledError):
                    self._request_info(url, finished, size_probe=size_probe, retry=False)
                else:
                    finished(reply)

        reply.finished.connect(receive)

    def cancel_check(self) -> None:
        reply, self._reply = self._reply, None
        self._requested = None
        if reply is not None:
            reply.abort()

    @staticmethod
    def _metadata(reply: QNetworkReply) -> dict:
        if reply.error() == QNetworkReply.NoError:
            try:
                result = json.loads(bytes(reply.readAll()))
                if isinstance(result, dict):
                    return result
            except ValueError:
                pass
        return {}

    def _emit_release(self, release: CodexRelease) -> None:
        requested, self._requested = self._requested, None
        if requested:
            executable, installed, install_executable = requested
            self.checked.emit(executable, installed, replace(release, install_executable=install_executable))

    def _check_latest(self, reply: QNetworkReply, npm: bool) -> None:
        result = self._metadata(reply)
        if npm:
            latest = result.get("version")
        else:
            tag = result.get("tag_name")
            latest = tag.removeprefix("rust-v") if isinstance(tag, str) and not result.get("prerelease") else ""
        if not isinstance(latest, str) or not re.fullmatch(r"\d+\.\d+\.\d+", latest):
            self._emit_release(CodexRelease())
            return

        installed = codex_version_key(self._requested[1]) if self._requested else None
        if installed is None or codex_version_key(latest) <= installed:
            self._emit_release(CodexRelease(latest))
            return
        if not npm:
            arch = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"
            asset_name = f"codex-package-{arch}-pc-windows-msvc.tar.gz"
            size = next((asset.get("size") for asset in result.get("assets") or ()
                         if isinstance(asset, dict) and asset.get("name") == asset_name), None)
            self._emit_release(CodexRelease(latest, size=size if isinstance(size, int) and size > 0 else None))
            return
        self._check_npm_platform(latest, result)

    def _check_npm_platform(self, latest: str, result: dict) -> None:
        arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
        name = f"@openai/codex-win32-{arch}"
        wrapper = _npm_archive_metadata(result)
        dependencies = result.get("optionalDependencies")
        spec = dependencies.get(name) if isinstance(dependencies, dict) else None
        if not wrapper or not isinstance(spec, str):
            self._emit_release(CodexRelease(latest))
            return
        package, _, version = spec[4:].rpartition("@") if spec.startswith("npm:") else (name, "@", spec)
        if package not in (name, "@openai/codex") or not codex_version_key(version):
            self._emit_release(CodexRelease(latest))
            return

        def platform_checked(reply):
            binary = _npm_archive_metadata(self._metadata(reply))
            if binary:
                self._check_archive_sizes(latest, (wrapper, binary), ())
            else:
                self._emit_release(CodexRelease(latest))

        self._request_info(f"{NPM_REGISTRY}/{quote(package, safe='@')}/{quote(version, safe='')}", platform_checked)

    def _check_archive_sizes(self, latest: str, pending: tuple, archives: tuple[CodexArchive, ...]) -> None:
        if not pending:
            self._emit_release(CodexRelease(latest, archives, sum(archive.size for archive in archives)))
            return
        url, integrity = pending[0]

        def size_checked(reply):
            content_range = bytes(reply.rawHeader("Content-Range"))
            match = re.fullmatch(rb"bytes 0-0/([1-9][0-9]{0,9})", content_range)
            if reply.error() != QNetworkReply.NoError or not match:
                self._emit_release(CodexRelease(latest))
                return
            size = int(match.group(1))
            self._check_archive_sizes(latest, pending[1:], (*archives, CodexArchive(url, integrity, size)))

        self._request_info(url, size_checked, size_probe=True)

    def download(self, archives: tuple[CodexArchive, ...]) -> None:
        self.installing = True
        self.install_error = ""
        try:
            self._download_dir = TemporaryDirectory(prefix="companion-codex-update-", ignore_cleanup_errors=True)
        except OSError:
            self.installing = False
            self.downloaded.emit(False)
            return
        self._download_next(archives, 0, sum(archive.size for archive in archives))

    def _download_next(self, pending: tuple[CodexArchive, ...], completed: int, total: int) -> None:
        if not pending:
            self.downloaded.emit(True)
            return
        archive = pending[0]
        path = Path(self._download_dir.name) / f"codex-{len(self._archive_files)}.tgz"
        try:
            destination = path.open("w+b")
        except OSError:
            self._download_failed()
            return

        blocks = iter(range(0, archive.size, self.DOWNLOAD_BLOCK_SIZE))
        active: set[QNetworkReply] = set()
        written = 0
        stopped = False

        def finish_archive(succeeded: bool):
            nonlocal stopped
            if stopped:
                return
            stopped = True
            self._cancel_archive = None
            for reply in tuple(active):
                reply.abort()
            try:
                destination.close()
                if succeeded:
                    with path.open("rb") as source:
                        digest = hashlib.file_digest(source, "sha512").digest()
                    integrity = "sha512-" + base64.b64encode(digest).decode("ascii")
                    succeeded = written == archive.size and integrity == archive.integrity
            except OSError:
                succeeded = False
            if not succeeded:
                self._download_failed()
                return
            self._archive_files.append(str(path))
            self._download_next(pending[1:], completed + written, total)

        def next_block():
            start = next(blocks, None)
            if start is not None:
                end = min(start + self.DOWNLOAD_BLOCK_SIZE, archive.size) - 1
                download_block(start, end)
            elif not active:
                finish_archive(True)

        def download_block(start: int, end: int, retries: int = 0):
            position = start
            ranged = start > 0 or end < archive.size - 1
            request = QNetworkRequest(QUrl(archive.url))
            request.setRawHeader(b"Accept-Encoding", b"identity")
            request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.SameOriginRedirectPolicy)
            if ranged:
                request.setRawHeader(b"Range", f"bytes={start}-{end}".encode("ascii"))
            reply = self._network.get(request)
            reply.setReadBufferSize(512 * 1024)
            active.add(reply)
            timeout = QTimer(reply)
            timeout.setSingleShot(True)
            timeout.setInterval(30000)
            timeout.timeout.connect(reply.abort)
            timeout.start()

            def write_chunk():
                nonlocal position, written
                if stopped or not reply.bytesAvailable():
                    return
                if ranged and (reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) != 206
                               or bytes(reply.rawHeader("Content-Range")) != f"bytes {start}-{end}/{archive.size}".encode("ascii")):
                    finish_archive(False)
                    return
                data = bytes(reply.readAll())
                try:
                    if position + len(data) > end + 1:
                        raise OSError("Unexpected archive size")
                    destination.seek(position)
                    destination.write(data)
                except OSError:
                    finish_archive(False)
                    return
                position += len(data)
                written += len(data)
                timeout.start()
                self.download_progress.emit(completed + written, total)

            def block_finished():
                write_chunk()
                timeout.stop()
                active.discard(reply)
                reply.deleteLater()
                if stopped:
                    return
                if position == end + 1:
                    next_block()
                elif retries < 2:
                    download_block(position, end, retries + 1)
                else:
                    finish_archive(False)

            reply.readyRead.connect(write_chunk)
            reply.finished.connect(block_finished)

        self._cancel_archive = lambda: finish_archive(False)
        for _ in range(min(self.PARALLEL_DOWNLOADS, (archive.size - 1) // self.DOWNLOAD_BLOCK_SIZE + 1)):
            next_block()

    def _download_failed(self) -> None:
        self._clear_archives()
        self.installing = False
        self.install_error = tr("Le téléchargement de Codex a échoué.")
        self.downloaded.emit(False)

    def cancel_download(self) -> None:
        if self._cancel_archive is not None:
            self._cancel_archive()
        elif self._archive_files and self._installer.state() == QProcess.NotRunning:
            self._clear_archives()
            self.installing = False

    def _clear_archives(self) -> None:
        self._archive_files.clear()
        if self._download_dir:
            self._download_dir.cleanup()
            self._download_dir = None

    def install(self, command: tuple[str, list[str]]) -> None:
        self.installing = True
        self.install_error = ""
        program, arguments = command
        if self._archive_files:
            self._install_after_cache = program, [*arguments, "--prefer-offline"]
            arguments = [arguments[0], "cache", "add", "--no-update-notifier",
                         *(Path(archive).as_uri() for archive in self._archive_files)]
        self._start_installer(program, arguments)

    def _start_installer(self, program: str, arguments: list[str]) -> None:
        self._installer.start(program, arguments)
        self._installer.closeWriteChannel()

    def _install_error(self, error) -> None:
        if error == QProcess.FailedToStart and self.installing:
            self.install_error = tr("Impossible de démarrer l’installateur de Codex.")
            self._install_finished(1, QProcess.CrashExit)

    def _install_finished(self, code: int, status) -> None:
        succeeded = code == 0 and status == QProcess.NormalExit
        next_command, self._install_after_cache = self._install_after_cache, None
        self._clear_archives()
        if next_command and succeeded:
            self._start_installer(*next_command)
            return
        if not succeeded and not self.install_error:
            self.install_error = tr("L’installateur s’est arrêté avec le code {code}.").format(code=code)
        self.installing = False
        self.installed.emit(succeeded)


class CodexProbe(QObject):
    ready = Signal(str, str)
    failed = Signal(object)
    TIMEOUT_MS = 10000

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._error)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda: self._fail(tr("Codex ne répond pas. Réessayez ou sélectionnez une autre installation.")))
        self._done = True
        self._path = ""

    def check(self, executable: str) -> None:
        self.cancel()
        self._done = False
        self._path = executable
        self.process.setProgram(executable)
        self.process.setArguments(["--version"])
        self.timer.start(self.TIMEOUT_MS)
        self.process.start()

    def cancel(self) -> None:
        self._done = True
        self.timer.stop()
        if self.process.state() != QProcess.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1000)

    def _error(self, _error) -> None:
        self._fail(tr("Impossible d'exécuter Codex. Vérifiez le fichier sélectionné et son installation."))

    def _fail(self, message: str) -> None:
        if self._done:
            return
        self.cancel()
        self.failed.emit(message)

    def _finished(self, code: int, _status) -> None:
        if self._done:
            return
        output = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="replace")
        version = re.search(r"^codex-cli\s+(\d+\.\d+\.\d+[^\s]*)\s*$", output, re.MULTILINE)
        if code != 0 or version is None:
            self._fail(tr("Ce fichier n'est pas un moteur Codex utilisable. Installez Codex ou choisissez son fichier codex.exe."))
            return
        self._done = True
        self.timer.stop()
        self.ready.emit(self._path, version.group(1))
