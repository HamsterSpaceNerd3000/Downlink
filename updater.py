"""GitHub Release updater for Downlink."""

import ctypes
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading

from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox
from urllib.parse import quote, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    Request,
    build_opener,
)

from app_support import (
    APP_DATA_DIR,
    APP_VERSION,
    debug_log,
)

from update_notes import (
    save_pending_update_notes,
    show_pending_update_notes,
)


REPOSITORY = "HamsterSpaceNerd3000/Downlink"

ASSET_NAME = "DownlinkSetup.exe"

RELEASE_API = (
    f"https://api.github.com/repos/"
    f"{REPOSITORY}/releases/latest"
)

MAX_INSTALLER_SIZE = 1024 ** 3

ALLOWED_HOSTS = {
    "api.github.com",
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
    "github-releases.githubusercontent.com",
}


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str
    notes: str = ""


def version_tuple(version):

    match = re.fullmatch(
        r"v?(\d+)\.(\d+)\.(\d+)",
        str(version).strip(),
    )

    if not match:

        raise ValueError(
            f"Unsupported version format: {version!r}"
        )

    return tuple(
        int(part)
        for part in match.groups()
    )


def trusted_url(url):

    parsed = urlsplit(url)

    return (
        parsed.scheme == "https"
        and parsed.hostname in ALLOWED_HOSTS
        and not parsed.username
        and not parsed.password
        and parsed.port in (None, 443)
    )


class GitHubRedirect(HTTPRedirectHandler):

    def redirect_request(
        self,
        req,
        fp,
        code,
        msg,
        headers,
        newurl,
    ):

        if not trusted_url(newurl):

            raise RuntimeError(
                "Untrusted update redirect."
            )

        return super().redirect_request(
            req,
            fp,
            code,
            msg,
            headers,
            newurl,
        )


OPENER = build_opener(GitHubRedirect())


def open_url(url, accept):

    if not trusted_url(url):

        raise RuntimeError(
            "Untrusted update URL."
        )

    request = Request(
        url,
        headers={
            "User-Agent": f"Downlink/{APP_VERSION}",
            "Accept": accept,
        },
    )

    return OPENER.open(
        request,
        timeout=25,
    )


def parse_release(data):

    if data.get("draft") or data.get("prerelease"):
        return None

    tag = data["tag_name"]

    if version_tuple(tag) <= version_tuple(APP_VERSION):
        return None

    assets = [
        asset
        for asset in data.get("assets", [])
        if asset.get("name") == ASSET_NAME
        and asset.get("state") == "uploaded"
    ]

    if len(assets) != 1:

        raise RuntimeError(
            f"Release {tag} must contain {ASSET_NAME}."
        )

    asset = assets[0]

    expected_url = (
        f"https://github.com/{REPOSITORY}/releases/download/"
        f"{quote(tag, safe='')}/"
        f"{quote(ASSET_NAME, safe='')}"
    )

    if asset.get("browser_download_url") != expected_url:

        raise RuntimeError(
            "Installer URL does not match Downlink's release."
        )

    digest = asset.get("digest", "")

    if (
        not isinstance(digest, str)
        or not re.fullmatch(
            r"sha256:[0-9a-fA-F]{64}",
            digest,
        )
    ):

        raise RuntimeError(
            "The installer has no valid SHA-256 digest."
        )

    size = asset.get("size")

    if (
        type(size) is not int
        or not 0 < size <= MAX_INSTALLER_SIZE
    ):

        raise RuntimeError(
            "Invalid installer size."
        )

    notes = data.get("body")

    return Release(
        tag,
        expected_url,
        size,
        digest.split(":", 1)[1].lower(),
        notes if isinstance(notes, str) else "",
    )


def check_release():

    with open_url(
        RELEASE_API,
        "application/vnd.github+json",
    ) as response:

        data = json.loads(
            response.read(2 * 1024 * 1024)
        )

    return parse_release(data)


def download_release(
    release,
    progress,
    cancel,
):

    folder = Path(
        tempfile.mkdtemp(
            prefix="downlink-update-"
        )
    )

    path = folder / ASSET_NAME

    partial = path.with_suffix(
        ".exe.part"
    )

    sha = hashlib.sha256()

    total = 0
    last_percent = -1

    try:

        with open_url(
            release.url,
            "application/octet-stream",
        ) as response, partial.open("wb") as file:

            while True:

                if cancel.is_set():

                    raise RuntimeError(
                        "Download cancelled."
                    )

                block = response.read(
                    256 * 1024
                )

                if not block:
                    break

                total += len(block)

                if total > release.size:

                    raise RuntimeError(
                        "Unexpected installer size."
                    )

                sha.update(block)

                file.write(block)

                percent = int(
                    total * 100 / release.size
                )

                if percent != last_percent:

                    progress(percent)

                    last_percent = percent

        if (
            total != release.size
            or sha.hexdigest() != release.sha256
        ):

            raise RuntimeError(
                "Installer verification failed."
            )

        partial.replace(path)

        return path

    except Exception:

        shutil.rmtree(
            folder,
            ignore_errors=True,
        )

        raise


# Independent Windows update helper.
#
# It waits until Downlink has completely exited
# before executing the Inno Setup installer.

INSTALL_SCRIPT = r"""

$ErrorActionPreference = 'Stop'

$setup = $env:DOWNLINK_UPDATE_SETUP
$appExe = $env:DOWNLINK_UPDATE_EXE
$expected = $env:DOWNLINK_UPDATE_SHA256
$log = $env:DOWNLINK_UPDATE_LOG


function Write-UpdateLog($message) {

    Add-Content -LiteralPath $log -Value (
        (Get-Date -Format s) + ' ' + $message
    ) -Encoding UTF8

}


function Wait-ForExit($proc) {

    if ($null -eq $proc) {
        return
    }

    try {

        Wait-Process `
            -InputObject $proc `
            -Timeout 120 `
            -ErrorAction Stop

    } catch {

        if (-not $proc.HasExited) {
            throw
        }
    }
}


try {

    $appProcess = Get-Process `
        -Id ([int]$env:DOWNLINK_UPDATE_PID) `
        -ErrorAction SilentlyContinue

    $parent = Get-Process `
        -Id ([int]$env:DOWNLINK_UPDATE_PARENT) `
        -ErrorAction SilentlyContinue

    # PyInstaller one-file builds may have a separate
    # bootloader process that also needs to exit.

    $sameParent = $parent -and ($parent.Path -ieq $appExe)

    Write-UpdateLog 'Waiting for Downlink to close.'

    Wait-ForExit $appProcess

    if ($sameParent) {
        Wait-ForExit $parent
    }

    # Verify the installer a second time before execution.

    $actual = (
        Get-FileHash `
            -LiteralPath $setup `
            -Algorithm SHA256
    ).Hash

    if ($actual -ine $expected) {
        throw 'Installer checksum mismatch.'
    }

    Write-UpdateLog 'Starting verified installer.'

    $flags = @(

        '/SP-',

        '/SILENT',

        '/NORESTART',

        '/NORESTARTAPPLICATIONS',

        '/NOCLOSEAPPLICATIONS',

        '/RESTARTEXITCODE=3010'
    )

    $result = Start-Process `
        -FilePath $setup `
        -Verb Open `
        -ArgumentList $flags `
        -Wait `
        -PassThru

    Write-UpdateLog (
        'Installer exit code: ' + $result.ExitCode
    )

    if ($result.ExitCode -eq 3010) {

        Add-Type -AssemblyName System.Windows.Forms

        [void][System.Windows.Forms.MessageBox]::Show(
            'Update installed. Please restart Windows before opening Downlink.',
            'Downlink Update'
        )

    } elseif ($result.ExitCode -eq 0) {

        if (
            -not (Test-Path -LiteralPath $appExe -PathType Leaf)
        ) {
            throw 'Update installed, but Downlink.exe could not be located.'
        }

        Start-Process `
            -FilePath $appExe `
            -WorkingDirectory (Split-Path -Parent $appExe)

    } else {

        throw (
            'Installer failed with exit code ' +
            $result.ExitCode
        )
    }

    Remove-Item `
        -LiteralPath $setup `
        -ErrorAction SilentlyContinue

    try {
        [System.IO.Directory]::Delete(
            (Split-Path -Parent $setup),
            $false
        )
    } catch {}

} catch {

    $message = $_.Exception.Message

    try {
        Write-UpdateLog $message
    } catch {}

    Add-Type -AssemblyName System.Windows.Forms

    [void][System.Windows.Forms.MessageBox]::Show(

        "Downlink could not finish the update: $message" +
        [Environment]::NewLine +
        "Log: $log",

        'Downlink Update'
    )
}

"""


def launch_installer(path, release):

    if (
        sys.platform != "win32"
        or not getattr(sys, "frozen", False)
    ):

        raise RuntimeError(
            "Updates can only be installed by "
            "the packaged Windows application."
        )

    try:
        save_pending_update_notes(
            release.version,
            release.notes,
        )

    except OSError as exc:
        debug_log(
            f"UPDATE_NOTES_SAVE_FAILED {exc}"
        )

    log = (
        Path(APP_DATA_DIR)
        / "downlink-update.log"
    )

    log.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    env = os.environ.copy()

    env.update({

        "DOWNLINK_UPDATE_SETUP":
            str(path.resolve()),

        "DOWNLINK_UPDATE_EXE":
            str(Path(sys.executable).resolve()),

        "DOWNLINK_UPDATE_SHA256":
            release.sha256,

        "DOWNLINK_UPDATE_LOG":
            str(log.resolve()),

        "DOWNLINK_UPDATE_PID":
            str(os.getpid()),

        "DOWNLINK_UPDATE_PARENT":
            str(os.getppid()),

        "PYINSTALLER_RESET_ENVIRONMENT":
            "1",
    })

    powershell = (
        Path(os.environ["SystemRoot"])
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )

    # Prevent PyInstaller's bundled DLL directory from
    # interfering with external Windows executables.

    ctypes.windll.kernel32.SetDllDirectoryW(None)

    try:

        subprocess.Popen(

            [
                str(powershell),
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                INSTALL_SCRIPT,
            ],

            env=env,

            cwd=str(path.parent),

            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    finally:

        ctypes.windll.kernel32.SetDllDirectoryW(
            getattr(sys, "_MEIPASS", None)
        )


class UpdateManager:

    def __init__(
        self,
        app,
        close_app,
    ):

        self.app = app
        self.close_app = close_app

        self.events = queue.Queue()

        self.cancel = threading.Event()

        self.busy = False
        self.closed = False

        self.after_id = None
        self.manual = False

    def status(self, text):

        self.app.status.configure(
            text=text
        )

    def check(self, manual=False):

        if self.closed or self.busy:
            return

        if show_pending_update_notes(self.app):
            return

        # Do not install updates over a development checkout.

        if (
            sys.platform != "win32"
            or not getattr(sys, "frozen", False)
        ):

            if manual:

                messagebox.showinfo(

                    "Downlink Updates",

                    "Automatic installation is available "
                    "in the packaged Windows executable.",

                    parent=self.app,
                )

            return

        self.manual = manual

        self.busy = True

        if manual:

            self.status(
                "Checking for updates..."
            )

        self._start(
            "checked",
            check_release,
        )

    def _start(
        self,
        result_type,
        job,
    ):

        def worker():

            try:

                self.events.put(
                    (result_type, job())
                )

            except Exception as exc:

                self.events.put(
                    ("error", str(exc))
                )

        threading.Thread(
            target=worker,
            daemon=True,
        ).start()

        self.after_id = self.app.after(
            100,
            self._poll,
        )

    def _poll(self):

        self.after_id = None

        if self.closed:
            return

        while True:

            try:

                kind, value = (
                    self.events.get_nowait()
                )

            except queue.Empty:

                self.after_id = self.app.after(
                    150,
                    self._poll,
                )

                return

            if kind == "progress":

                self.status(
                    f"Downloading update... {value}%"
                )

                continue

            if kind == "checked":

                if value is None:

                    self.busy = False

                    if self.manual:

                        self.status(
                            "Downlink is up to date."
                        )

                    return

                self.release = value

                accepted = messagebox.askyesno(

                    "Downlink Update Available",

                    f"Downlink {value.version} is available.\n"
                    f"Installed version: {APP_VERSION}\n\n"
                    f"Download the update "
                    f"({value.size / 1024**2:.0f} MB)?",

                    parent=self.app,
                )

                if accepted:

                    self.manual = True

                    self.status(
                        "Downloading update..."
                    )

                    self._start(

                        "downloaded",

                        lambda: download_release(

                            value,

                            lambda percent:
                                self.events.put(
                                    ("progress", percent)
                                ),

                            self.cancel,
                        ),
                    )

                else:

                    self.busy = False

                return

            if kind == "downloaded":

                path = value

                accepted = messagebox.askyesno(

                    "Downlink Update Ready",

                    "The verified update is ready.\n\n"
                    "Install now? All playback windows "
                    "will close. Downlink will reopen "
                    "after a successful installation.",

                    parent=self.app,
                )

                if not accepted:

                    shutil.rmtree(
                        path.parent,
                        ignore_errors=True,
                    )

                    self.status(
                        "Update postponed."
                    )

                    self.busy = False

                    return

                try:

                    launch_installer(
                        path,
                        self.release,
                    )

                except Exception as exc:

                    shutil.rmtree(
                        path.parent,
                        ignore_errors=True,
                    )

                    self.status(
                        "Could not start the installer."
                    )

                    self.busy = False

                    messagebox.showerror(

                        "Downlink Update",

                        str(exc),

                        parent=self.app,
                    )

                    return

                self.close_app()

                return

            if kind == "error":

                self.busy = False

                debug_log(
                    f"UPDATE_FAILED error={value}"
                )

                if self.manual:

                    self.status(
                        "Update failed."
                    )

                    messagebox.showerror(

                        "Downlink Update",

                        value,

                        parent=self.app,
                    )

                return

    def close(self):

        self.closed = True

        self.cancel.set()

        if self.after_id is not None:

            try:

                self.app.after_cancel(
                    self.after_id
                )

            except Exception:

                pass

            self.after_id = None