"""End-to-end tests of the real server and its background jobs (see run.sh)."""
import base64
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import struct
import sys
import tarfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile

if os.environ.get("PM_SANDBOX") != "1":
    sys.exit("Run tests/backend/run.sh: these tests erase /data, /user and /mnt.")

BASE = "http://127.0.0.1:8082"
UID = "10000000"
TITLE = "PPSA00001"
SAVES = f"/user/home/{UID}/savedata_prospero/{TITLE}"


class FtpServer:
    """Just enough FTP for the uploader. Keeps every stored file in memory."""

    def __init__(self, fail=False, delay=0.0):
        # fail: True refuses every upload, a number refuses that many.
        self.fail, self.delay, self.files, self.logins = fail, delay, {}, []
        self.stores, self.down = 0, False
        self.refuse, self.size, self.lose = False, True, 0  # answer SIZE; bytes dropped from each file
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            if self.down:
                conn.close()
                continue
            threading.Thread(target=self._session, args=(conn,), daemon=True).start()

    def _session(self, conn):
        cwd, user, data = [], "", None
        with conn, conn.makefile("rb") as lines:
            def reply(text):
                conn.sendall((text + "\r\n").encode())
            reply("220 ready")
            for raw in lines:
                command, _, arg = raw.decode().strip().partition(" ")
                command = command.upper()
                if command == "USER":
                    user = arg
                    reply("331 password please")
                elif command == "PASS":
                    self.logins.append((user, arg))
                    reply("530 no" if self.refuse else "230 ok")
                elif command in ("TYPE", "MKD"):
                    reply("257 ok" if command == "MKD" else "200 ok")
                elif command == "CWD":
                    cwd = [] if arg == "/" else cwd + [arg]
                    reply("250 ok")
                elif command == "PASV":
                    data = socket.create_server(("127.0.0.1", 0))
                    port = data.getsockname()[1]
                    reply(f"227 Entering Passive Mode (127,0,0,1,{port >> 8},{port & 255})")
                elif command == "NLST":
                    prefix = "".join(part + "/" for part in cwd)
                    names = sorted({k[len(prefix):].split("/")[0] for k in self.files if k.startswith(prefix)})
                    reply("150 list follows")
                    peer, _ = data.accept()
                    with peer:
                        peer.sendall("".join(n + "\r\n" for n in names).encode())
                    reply("226 done")
                elif command == "STOR":
                    self.stores += 1
                    if self.fail is True or self.stores <= self.fail:
                        reply("550 disk full")
                        continue
                    reply("150 send it")
                    peer, _ = data.accept()
                    time.sleep(self.delay)
                    with peer:
                        body = b"".join(iter(lambda: peer.recv(65536), b""))
                    self.files["/".join(cwd + [arg])] = body[:len(body) - self.lose]
                    reply("226 stored")
                elif command == "SIZE" and self.size:
                    reply(f"213 {len(self.files.get('/'.join(cwd + [arg]), b''))}")
                elif command == "DELE":
                    self.files.pop("/".join(cwd + [arg]), None)
                    reply("250 gone")
                elif command == "QUIT":
                    reply("221 bye")
                    return
                else:
                    reply("502 not supported")

    def close(self):
        self.sock.close()


def call(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(BASE + path, data=data, method="GET" if data is None else "POST",
                                     headers={"X-PManager-Request": "1"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read().decode(errors="replace")


def api(path, body=None):
    return json.loads(call(path, body))


def wait_for(check, what, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        try:
            result = check()
        except OSError:
            result = None
        if result:
            return result
        time.sleep(0.1)
    raise AssertionError("timed out waiting for " + what)


def put(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(content)


def make_sfo(title, slot):
    entries = [("ACCOUNT_ID", struct.pack("<Q", 0x1122334455667788)), ("FORMAT", b"obs\0"),
               ("MAINTITLE", b"Test game\0"), ("SAVEDATA_BLOCKS", struct.pack("<Q", 96)),
               ("SAVEDATA_DIRECTORY", slot.encode() + b"\0"), ("TITLE_ID", title.encode() + b"\0")]
    index, keys, data = b"", b"", b""
    for key, value in entries:
        index += struct.pack("<HHIII", len(keys), 0x0204, len(value), len(value), len(data))
        keys += key.encode() + b"\0"
        data += value
    start = 20 + len(index)
    return struct.pack("<4sIIII", b"\0PSF", 0x101, start, start + len(keys), len(entries)) + index + keys + data


def image(files):
    """A PS4 save image the fake PS5 (stubs.c) can open."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(content), 0o777
            archive.addfile(info, io.BytesIO(content))
    return b"\1" + bytes(4095) + out.getvalue()


def in_image(blob):
    with tarfile.open(fileobj=io.BytesIO(blob[4096:])) as archive:
        return {m.name.removeprefix("./"): archive.extractfile(m).read() for m in archive if m.isfile()}


def read(path):
    with open(path, "rb") as handle:
        return handle.read()


def unzip(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        assert archive.testzip() is None, "corrupt zip"
        return {name: archive.read(name) for name in archive.namelist()}


class BackendTest(unittest.TestCase):
    def setUp(self):
        for top in ("/data", "/user", "/mnt", "/system_data"):
            for name in os.listdir(top):
                shutil.rmtree(f"{top}/{name}", ignore_errors=True) if os.path.isdir(f"{top}/{name}") \
                    else os.remove(f"{top}/{name}")
        os.makedirs("/data/test")
        os.makedirs("/data/garlic")
        self.saves = {"sdimg_SLOT1": os.urandom(300_000), "sdimg_SLOT2": os.urandom(1_500_000)}
        for name, content in self.saves.items():
            put(f"{SAVES}/{name}", content)
        self.expected = {f"{TITLE}/{UID}/{name}": content for name, content in self.saves.items()}
        self.servers, self.processes = [], []
        self.start()

    def tearDown(self):
        if os.environ.get("PM_LOG") and os.path.exists("/data/test/server.log"):
            with open("/data/test/server.log", errors="replace") as log:
                print(log.read()[-3000:], file=sys.stderr)
            try:
                print("== api/log", call("/api/log")[-2500:], file=sys.stderr)
                print("== auto", call("/api/cloud/auto_status"), file=sys.stderr)
                with open("/data/garlic/cloud.json") as handle:
                    print("== config", handle.read(), file=sys.stderr)
            except OSError as error:
                print("no diagnostics:", error, file=sys.stderr)
        for process in self.processes:
            process.kill()
            process.wait()
        for server in self.servers:
            server.close()
        self.assertFalse(os.path.exists("/data/test/notifications"), "a message was shown on the PS5 screen")

    def start(self):
        with open("/data/test/server.log", "ab") as log:
            process = subprocess.Popen([os.environ["PM_BINARY"]], stdout=log, stderr=log)
        self.processes.append(process)
        wait_for(lambda: call("/api/log") is not None and process.poll() is None, "the server to start")
        return process

    def ftp(self, **options):
        server = FtpServer(**options)
        self.servers.append(server)
        return server

    def configure(self, *servers, auto=False, enabled=True, password="secret", drive=False):
        config = {
            "enabled": enabled,
            "provider": "ftp",
            "ftp_servers": [{"host": "127.0.0.1", "port": s.port, "user": f"user{i}",
                             "pass": password, "remote_path": "/backups"}
                            for i, s in enumerate(servers)],
            "backup_targets": {"local": {"enabled": False}, "usb": {"enabled": False},
                               "ftp": {"enabled": bool(servers)}, "google_drive": {"enabled": drive}},
            "auto_backup": {"enabled": auto, "poll_seconds": 1, "settle_seconds": 1},
        }
        self.assertNotIn("error", api("/api/settings/cloud", config))

    def job(self):
        return api("/api/cloud/status")

    def backup(self, target=""):
        suffix = f"&target={target}" if target else ""
        self.assertEqual(api(f"/api/cloud/upload_title?id={TITLE}{suffix}"), {"ok": True})
        wait_for(lambda: not self.job()["running"], "the backup job")
        return self.job()

    def stored(self, server):
        self.assertEqual(len(server.files), 1, list(server.files))
        return unzip(next(iter(server.files.values())))

    # ── manual backups ──────────────────────────────────────────

    def test_ftp_backup_reaches_every_server_byte_for_byte(self):
        first, second = self.ftp(), self.ftp()
        self.configure(first, second)
        job = self.backup("ftp")
        self.assertTrue(job["last_ok"], job)
        self.assertEqual(self.stored(first), self.expected)
        self.assertEqual(self.stored(second), self.expected)
        self.assertEqual(second.logins, [("user1", "secret")])

    def test_one_failing_server_does_not_stop_the_others(self):
        broken, good = self.ftp(fail=True), self.ftp()
        self.configure(broken, good)
        job = self.backup("ftp")
        self.assertEqual(self.stored(good), self.expected)
        self.assertIn("1/2", json.dumps(job))

    def test_failure_is_reported_when_no_server_accepts(self):
        self.configure(self.ftp(fail=True))
        job = self.backup("ftp")
        self.assertFalse(job["last_ok"], job)

    def test_local_and_usb_destinations_write_a_valid_zip(self):
        put("/mnt/usb0/save-here", b"")
        self.configure()
        for target, folder in (("local", "/data/garlic/backups"), ("usb", "/mnt/usb0/garlic-backups")):
            job = self.backup(target)
            self.assertTrue(job["last_ok"], (target, job))
            found = [os.path.join(d, f) for d, _, files in os.walk(folder) for f in files]
            self.assertEqual(len(found), 1, found)
            with open(found[0], "rb") as handle:
                self.assertEqual(unzip(handle.read()), self.expected)

    def test_chosen_destination_overrides_the_saved_ones(self):
        server = self.ftp()
        self.configure(server)
        self.assertTrue(self.backup("local")["last_ok"])
        self.assertEqual(server.files, {}, "a local backup must not also upload")
        self.assertIn("error", api(f"/api/cloud/upload_title?id={TITLE}&target=bogus"))

    def test_chosen_destination_works_with_the_switch_off(self):
        self.configure(enabled=False)
        self.assertFalse(self.backup()["last_ok"])
        self.assertTrue(self.backup("local")["last_ok"])

    def test_second_job_is_refused_while_one_is_running(self):
        server = self.ftp(delay=2)
        self.configure(server)
        self.assertEqual(api(f"/api/cloud/upload_title?id={TITLE}&target=ftp"), {"ok": True})
        self.assertIn("error", api(f"/api/cloud/upload_title?id={TITLE}&target=ftp"))
        wait_for(lambda: not self.job()["running"], "the backup job")
        self.assertEqual(self.stored(server), self.expected)

    # ── settings ────────────────────────────────────────────────

    def test_saved_password_is_hidden_and_survives_a_resave(self):
        server = self.ftp()
        self.configure(server)
        shown = api("/api/settings/cloud")["config"]["ftp_servers"][0]["pass"]
        self.assertNotEqual(shown, "secret")
        self.configure(server, password=shown)
        self.assertTrue(self.backup("ftp")["last_ok"])
        self.assertEqual(server.logins[-1], ("user0", "secret"))

    def test_home_ports_and_hidden_payloads_survive_a_restart(self):
        layout = {"hidden": [], "links": [{"name": "Web", "port": 8080}],
                  "ports": {"ftpsrv": 2121}, "hiddenPayloads": ["websrv"]}
        self.assertEqual(api("/api/home", layout), {"ok": True})
        new = self.start()
        self.assertEqual(self.processes[0].wait(timeout=30), 0)
        self.assertIsNone(new.poll())
        self.assertEqual(wait_for(lambda: api("/api/home"), "the new copy to listen"), layout)

    # ── backup checks ───────────────────────────────────────────

    def test_a_shortened_ftp_copy_is_reported_and_removed(self):
        server = self.ftp()
        server.lose = 10
        self.configure(server)
        job = self.backup("ftp")
        self.assertFalse(job["last_ok"], job)
        self.assertIn("The server kept", job["last_error"])
        self.assertEqual(server.files, {})

    def test_a_server_without_size_still_takes_backups(self):
        server = self.ftp()
        server.size = False
        self.configure(server)
        self.assertTrue(self.backup("ftp")["last_ok"])
        self.assertIn("was not checked", str(call("/api/log")))

    def test_a_damaged_zip_is_not_sent_anywhere(self):
        put("/data/test/spoil_zip", b"")
        self.configure()
        job = self.backup("local")
        self.assertFalse(job["last_ok"], job)
        self.assertIn("failed its check", job["last_error"])
        self.assertEqual([f for _, _, files in os.walk("/data/garlic/backups") for f in files], [])

    # ── password ────────────────────────────────────────────────

    def status(self, path, body=None, cookie=None, headers=None):
        headers = {"X-PManager-Request": "1"} if headers is None else headers
        if cookie:
            headers = {**headers, "Cookie": cookie}
        request = urllib.request.Request(BASE + path, data=body, headers=headers,
                                         method="GET" if body is None else "POST")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode(errors="replace"), response.headers.get("Set-Cookie", "")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode(), ""

    def test_a_password_closes_everything_until_signed_in(self):
        _, body, cookie = self.status("/api/password", b"1234")
        self.assertIn('"ok":true', body)
        cookie = cookie.split(";")[0]
        for path in ("/api/settings/cloud", "/api/log", "/api/queue", "/api/password", "/api/saves"):
            self.assertEqual(self.status(path)[0], 401, path)
        self.assertEqual(self.status("/api/power/off", b"")[0], 401)
        self.assertEqual(self.status("/api/password", b"")[0], 401)
        self.assertIn("type=password", self.status("/")[1])
        self.assertEqual(self.status("/api/log", cookie=cookie)[0], 200)
        self.assertEqual(self.status("/api/log", cookie="pm_session=" + "0" * 32)[0], 401)
        self.assertEqual(self.status("/api/login", b"9999")[0], 401)
        self.assertEqual(self.status("/api/login", b"1234", headers={})[0], 400)
        _, _, again = self.status("/api/login", b"1234")
        self.assertEqual(again.split(";")[0], cookie)
        self.assertIn("HttpOnly", again)
        self.assertIn('"ok":true', self.status("/api/password", b"", cookie)[1])
        self.assertEqual(self.status("/api/log")[0], 200)

    def test_wrong_passwords_are_limited(self):
        self.assertIn('"ok":true', self.status("/api/password", b"secret99")[1])
        for _ in range(5):
            self.assertEqual(self.status("/api/login", b"nope")[0], 401)
        self.assertEqual(self.status("/api/login", b"secret99")[0], 429)

    def test_a_new_copy_can_still_replace_one_with_a_password(self):
        self.status("/api/password", b"1234")
        with open("/data/test/server.log", "ab") as log:
            new = subprocess.Popen([os.environ["PM_BINARY"]], stdout=log, stderr=log)
        self.processes.append(new)
        self.assertEqual(self.processes[0].wait(timeout=30), 0)
        self.assertIsNone(new.poll())

    # ── retries ─────────────────────────────────────────────────

    def test_a_passing_failure_is_retried(self):
        server = self.ftp(fail=2)
        self.configure(server)
        job = self.backup("ftp")
        self.assertTrue(job["last_ok"], job)
        self.assertEqual((job["failed"], server.stores), ("", 3))
        self.assertEqual(self.stored(server), self.expected)

    def test_retry_sends_only_to_the_server_that_failed(self):
        broken, good = self.ftp(fail=True), self.ftp()
        self.configure(broken, good)
        job = self.backup("ftp")
        self.assertEqual(job["failed"], f"ftp:127.0.0.1:{broken.port}:user0")
        self.assertEqual((broken.stores, good.stores), (3, 1))
        broken.fail = False
        only = urllib.parse.quote(job["failed"])
        api(f"/api/cloud/upload_title?id={TITLE}&target=ftp&only={only}")
        wait_for(lambda: not self.job()["running"], "the retry")
        self.assertEqual(good.stores, 1, "the good server must not get a second copy")
        self.assertEqual(self.stored(broken), self.expected)

    def pending(self):
        return api("/api/cloud/pending")["pending"]

    def fail_automatic_backup(self):
        server = self.ftp(fail=True)
        self.configure(server, auto=True)
        self.play(change=True)
        wait_for(lambda: self.pending() == [TITLE] and not self.job()["running"], "the failed backup to be remembered")
        return server

    def test_failed_automatic_backup_is_repeated_until_it_works(self):
        server = self.fail_automatic_backup()
        server.fail = False
        wait_for(lambda: server.files and not self.pending(), "the later attempt")
        self.assertEqual(self.stored(server), self.expected)

    def test_failed_automatic_backup_survives_a_restart(self):
        server = self.fail_automatic_backup()
        self.processes[0].kill()
        self.processes[0].wait()
        server.fail = False
        self.start()
        wait_for(lambda: server.files and not self.pending(), "the attempt after restarting")
        self.assertEqual(self.stored(server), self.expected)

    # ── where each game is backed up ────────────────────────────

    def places(self, refresh=False):
        if refresh:
            api("/api/backups?refresh=1")  # once: asking again would queue another check

        def done():
            answer = api("/api/backups")
            return not answer["checking"] and answer
        answer = wait_for(done, "the destinations to be checked")
        return {p["id"].split(":")[0]: (p["titles"], p["reachable"]) for p in answer["places"]}

    def test_backups_are_tagged_and_removed_files_are_noticed(self):
        server = self.ftp()
        self.configure(server)
        self.backup("ftp")
        self.backup("local")
        places = self.places()
        self.assertEqual((places["ftp"][0], places["local"][0]), ([TITLE], [TITLE]))
        server.files.clear()
        shutil.rmtree("/data/garlic/backups")
        places = self.places(refresh=True)
        self.assertEqual((places["ftp"][0], places["local"][0]), ([], []))

    def test_backups_made_elsewhere_are_found(self):
        server = self.ftp()
        server.files["backups/CUSA00009/all/old.zip"] = b"x"
        self.configure(server)
        put("/mnt/usb0/save-here", b"")
        put("/mnt/usb0/garlic-backups/CUSA00007/all/old.zip", b"x")
        places = self.places(refresh=True)
        self.assertEqual((places["ftp"][0], places["usb"][0]), (["CUSA00009"], ["CUSA00007"]))

    def test_cached_tags_survive_a_restart_while_a_server_is_down(self):
        server = self.ftp()
        self.configure(server)
        self.backup("ftp")
        server.down = True
        self.processes[0].kill()
        self.processes[0].wait()
        self.start()
        self.assertIn(TITLE, api("/api/backups")["places"][-1]["titles"])
        self.assertEqual(self.places(refresh=True)["ftp"], ([TITLE], False))

    def test_drive_uploads_stay_tagged_as_cloud(self):
        self.configure(self.ftp(), drive=True)
        api("/api/backups/drive?id=" + TITLE, {})
        self.assertEqual(self.places(refresh=True)["drive"][0], [TITLE])

    # ── unchanged games are skipped ─────────────────────────────

    def test_unchanged_game_is_not_copied_again(self):
        server = self.ftp()
        self.configure(server)
        self.backup("ftp")
        self.backup("local")
        for target in ("ftp", "local"):
            job = self.backup(target)
            self.assertTrue(job["last_ok"], job)
            self.assertIn("nothing copied", job["note"])
        self.assertEqual((server.stores, len(self.zips())), (1, 1))
        self.assertIn(f"{TITLE}: no changes, FTP 127.0.0.1 already has it", call("/api/log"))

    def test_changed_save_is_backed_up_again(self):
        server = self.ftp()
        self.configure(server)
        self.backup("ftp")
        changed = os.urandom(300_000)  # same size: only the content differs
        put(f"{SAVES}/sdimg_SLOT1", changed)
        time.sleep(1.1)  # file names carry the second they were made
        self.assertEqual(self.backup("ftp")["note"], "")
        self.assertEqual(server.stores, 2)
        newest = unzip(server.files[max(server.files)])
        self.assertEqual(newest[f"{TITLE}/{UID}/sdimg_SLOT1"], changed)

    def test_deleted_backup_is_made_again(self):
        server = self.ftp()
        self.configure(server)
        self.backup("ftp")
        self.backup("local")
        server.files.clear()
        shutil.rmtree("/data/garlic/backups")
        self.backup("ftp")
        self.backup("local")
        self.assertEqual((server.stores, len(self.zips())), (2, 1))

    def test_new_destination_gets_the_game_and_the_old_one_does_not(self):
        first, second = self.ftp(), self.ftp()
        self.configure(first)
        self.backup("ftp")
        self.configure(first, second)
        job = self.backup("ftp")
        self.assertIn("1 of 2", job["note"])
        self.assertEqual((first.stores, second.stores), (1, 1))
        self.assertEqual(self.stored(second), self.expected)

    def test_skipping_is_remembered_after_a_restart(self):
        server = self.ftp()
        self.configure(server)
        self.backup("ftp")
        self.processes[-1].kill()
        self.processes[-1].wait()
        self.start()
        self.backup("ftp")
        self.assertEqual(server.stores, 1)

    def zips(self):
        return [f for _, _, files in os.walk("/data/garlic/backups") for f in files if f.endswith(".zip")]

    # ── power off (the call is a stub, nothing is powered off) ──

    def power_off(self, header=True):
        headers = {"X-PManager-Request": "1"} if header else {}
        request = urllib.request.Request(BASE + "/api/power/off", data=b"", method="POST", headers=headers)
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    def shutdown_calls(self):
        try:
            with open("/data/test/shutdown_calls") as handle:
                return handle.read().split()
        except FileNotFoundError:
            return []

    def power_state(self, wanted):
        def reached():
            answer = api("/api/power/status")
            return answer["state"] == wanted and answer
        return wait_for(reached, f"power state {wanted}")

    def test_power_off_needs_the_page_header(self):
        self.assertIn("error", self.power_off(header=False))
        time.sleep(1)
        self.assertEqual(self.shutdown_calls(), [])

    def test_power_off_asks_once_with_an_empty_buffer(self):
        self.assertEqual(self.power_off(), {"ok": True})
        self.assertIn("already", self.power_off()["error"])
        wait_for(self.shutdown_calls, "the shutdown call")
        answer = self.power_state("failed")  # the stub leaves the server running
        self.assertIn("did not power off", answer["message"])
        self.assertEqual(self.shutdown_calls(), ["zeroed"])
        self.assertIn("Powering off the PS5", call("/api/log"))

    def test_refused_power_off_is_reported(self):
        put("/data/test/shutdown_code", b"-5")
        self.power_off()
        self.assertIn("0xfffffffb", self.power_state("failed")["message"])
        self.configure(self.ftp())
        self.assertTrue(self.backup("ftp")["last_ok"], "backups work again afterwards")

    def test_no_power_off_during_a_backup_or_transfer(self):
        self.configure(self.ftp(delay=2))
        self.assertEqual(api(f"/api/cloud/upload_title?id={TITLE}&target=ftp"), {"ok": True})
        self.assertIn("backup is running", self.power_off()["error"])
        wait_for(lambda: not self.job()["running"], "the backup job")
        self.assertTrue(api("/api/transfer_begin", {})["ok"])
        self.assertIn("transfer is running", self.power_off()["error"])
        time.sleep(1)
        self.assertEqual(self.shutdown_calls(), [])

    def test_usb_goes_to_the_drive_marked_save_here(self):
        put("/mnt/usb0/other-file", b"x")
        put("/mnt/usb3/save-here.txt", b"")
        self.configure()
        self.backup("usb")
        self.assertTrue(os.listdir(f"/mnt/usb3/garlic-backups/{TITLE}/all"))
        self.assertFalse(os.path.exists("/mnt/usb0/garlic-backups"))
        self.assertEqual(api("/api/usb_list")["marked"], [3])

    def test_usb_without_a_marked_drive_writes_nothing(self):
        put("/mnt/usb0/other-file", b"x")
        self.configure()
        job = self.backup("usb")
        self.assertIn("save-here", job["last_error"])
        self.assertFalse(os.path.exists("/mnt/usb0/garlic-backups"))

    # ── all destinations at once ────────────────────────────────

    def test_one_job_packages_once_and_uploads_to_every_destination_together(self):
        put("/mnt/usb0/save-here", b"")
        servers = [self.ftp(delay=2.0), self.ftp(delay=2.0)]
        self.configure(*servers)
        started = time.time()
        self.assertEqual(api(f"/api/cloud/upload_title?id={TITLE}&target=ftp%2Cusb%2Clocal"), {"ok": True})
        wait_for(lambda: not self.job()["running"], "the backup job")
        self.assertLess(time.time() - started, 3.8, "the two slow servers were served one after the other")
        self.assertEqual(self.job()["failed"], "")
        for server in servers:
            self.assertEqual(self.stored(server), self.expected)
        for folder in ("/data/garlic/backups", "/mnt/usb0/garlic-backups"):
            self.assertEqual(len(os.listdir(f"{folder}/{TITLE}/all")), 1, folder)
        self.assertEqual(str(call("/api/log")).count("Packaging 2 file(s)"), 1)

    def test_one_failing_destination_does_not_stop_the_others(self):
        broken, good = self.ftp(fail=True), self.ftp()
        self.configure(broken, good)
        self.assertEqual(api(f"/api/cloud/upload_title?id={TITLE}&target=ftp%2Clocal"), {"ok": True})
        wait_for(lambda: not self.job()["running"], "the backup job")
        self.assertIn(f":{broken.port}:", self.job()["failed"])
        self.assertNotIn(f":{good.port}:", self.job()["failed"])
        self.assertNotIn("local", self.job()["failed"])
        self.assertEqual(self.stored(good), self.expected)

    def test_unknown_destination_in_a_list_is_refused(self):
        self.configure()
        self.assertIn("error", api(f"/api/cloud/upload_title?id={TITLE}&target=local%2Ceverything"))

    # ── what every browser sees ─────────────────────────────────

    def post(self, path, body, headers={"X-PManager-Request": "1"}):
        request = urllib.request.Request(BASE + path, data=body, method="POST", headers=headers)
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def restart(self):
        self.processes[-1].kill()
        self.processes[-1].wait()
        self.start()

    def run_queue(self, dests, titles=(TITLE,), power=0):
        body = f"{UID}\t{dests}\t{power}\n" + "\n".join(f"{t}\tGame {t}" for t in titles)
        return self.post("/api/queue/run", body.encode())

    def queue(self):
        return api("/api/queue")["queue"]

    def queue_done(self, timeout=40):
        wait_for(lambda: not self.queue()["running"], "the queue to end", timeout)
        return [(i["id"], i["dest"], i["state"]) for i in self.queue()["items"]]

    def second_game(self):
        put(f"/user/home/{UID}/savedata_prospero/PPSA00002/sdimg_B", os.urandom(50_000))
        return (TITLE, "PPSA00002")

    def test_queue_copies_every_game_to_the_ps5_first_and_reuses_the_zip(self):
        server = self.ftp()
        self.configure(server)
        games = self.second_game()
        self.assertEqual(self.run_queue("local,cloud", games), {"ok": True})
        self.assertEqual(self.queue_done(), [(g, d, "done") for d in ("local", "cloud") for g in games])
        log = str(call("/api/log"))
        self.assertEqual(log.count("Packaging "), 2, "each game must be packaged once")
        self.assertLess(log.index("Backup job started: PPSA00002"), log.index("destination ftp"))
        self.assertEqual(len(server.files), 2)
        for blob in server.files.values():
            unzip(blob)
        self.assertEqual(len(self.zips()), 2, "the local ZIPs must stay")

    def test_queue_and_history_survive_a_restart_without_continuing(self):
        self.configure(self.ftp(delay=3))
        self.run_queue("cloud", self.second_game())
        wait_for(lambda: self.queue()["items"][0]["state"] == "running", "the first game")
        self.restart()
        queue = self.queue()
        self.assertFalse(queue["running"])
        self.assertEqual([i["state"] for i in queue["items"]], ["failed", "failed"])
        self.assertIn("Interrupted", queue["items"][0]["note"])
        self.assertEqual(self.post("/api/queue/retry", b""), {"ok": True})
        self.assertEqual({state for _, _, state in self.queue_done()}, {"done"})
        self.assertEqual(len(api("/api/history")["items"]), 2)
        self.assertEqual(self.post("/api/history/clear", b""), {"ok": True})
        self.assertEqual(api("/api/history")["items"], [])

    def test_queue_tries_failed_uploads_once_more_at_the_end(self):
        server = self.ftp(fail=4)   # three attempts, then one more in the second pass
        self.configure(server)
        self.run_queue("cloud")
        self.assertEqual(self.queue_done(), [(TITLE, "cloud", "done")])
        self.assertEqual(server.stores, 5)

    def test_queue_does_not_wait_for_a_dead_server_with_every_game(self):
        good = self.ftp()
        dead = types.SimpleNamespace(port=1)
        self.configure(good, dead)
        games = [TITLE] + [f"PPSA{n:05d}" for n in range(2, 8)]
        for game in games[1:]:
            put(f"/user/home/{UID}/savedata_prospero/{game}/sdimg_A", os.urandom(1000))
        self.run_queue("cloud", games)
        self.assertEqual({state for _, _, state in self.queue_done()}, {"failed"})
        self.assertEqual(len(good.files), 7, "the working server gets every game")
        log = str(call("/api/log"))
        self.assertEqual(log.count("attempt 1 of 3"), 2, "one full try per pass")
        self.assertIn("passed over", log)

    def test_a_silent_server_times_out(self):
        silent = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(silent.close)
        self.configure(types.SimpleNamespace(port=silent.getsockname()[1]))
        job = self.backup("ftp")
        self.assertFalse(job["last_ok"], job)
        self.assertIn("greeting", job["last_error"])

    def test_a_refused_login_is_not_repeated(self):
        server = self.ftp()
        server.refuse = True
        self.configure(server)
        self.assertIn("login failed", self.backup("ftp")["last_error"])
        self.assertEqual(len(server.logins), 1)

    def test_stop_and_clear(self):
        self.configure(self.ftp(delay=2))
        games = self.second_game()
        self.run_queue("cloud", games)
        self.assertIn("already running", self.run_queue("local")["error"])
        wait_for(lambda: self.queue()["items"][0]["state"] == "running", "the first game")
        self.post("/api/queue/stop", b"")
        self.assertEqual([s for _, _, s in self.queue_done()], ["done", "cancelled"])
        self.post("/api/queue/stop?clear=1", b"")
        self.assertEqual(self.queue()["items"], [])
        self.assertEqual(self.run_queue("local"), {"ok": True})
        self.assertEqual(self.queue_done(), [(TITLE, "local", "done")])

    def test_queue_powers_off_only_when_everything_worked(self):
        broken = self.ftp(fail=True)
        self.configure(broken)
        self.run_queue("local,cloud", power=1)
        self.queue_done()
        self.assertIn("Not powered off", self.queue()["message"])
        self.assertEqual(self.shutdown_calls(), [])
        broken.fail = False
        self.run_queue("local,cloud", power=1)
        wait_for(self.shutdown_calls, "the shutdown call")
        self.assertEqual(self.shutdown_calls(), ["zeroed"])

    def test_queue_refuses_bad_requests(self):
        for body in (b"x", b"10000000\tlocal\t0\n../../etc\tx", b"10000000\tnowhere\t0\nPPSA00001\tx", b"10000000\tlocal\t0"):
            self.assertIn("error", self.post("/api/queue/run", body), body)
        self.assertEqual(self.queue()["items"], [])

    def test_keep_last_deletes_only_older_backups_of_the_same_game(self):
        config = {"enabled": True, "backup_targets": {"keep_last": 2, "local": {"enabled": True}}}
        self.assertNotIn("error", api("/api/settings/cloud", config))
        self.assertEqual(api("/api/settings/cloud")["config"]["backup_targets"]["keep_last"], 2)
        folder = f"/data/garlic/backups/{TITLE}/all"
        old = [f"2020010{n}-000000_{TITLE}_all_enc.zip" for n in (1, 2, 3)]
        others = ["my own.zip", f"20200101-000000_{TITLE}_all_dec.zip", "notes.txt"]
        for name in old + others:
            put(f"{folder}/{name}", b"x")
        self.assertTrue(self.backup("local")["last_ok"])
        left = set(os.listdir(folder))
        self.assertEqual(left & set(old), {old[2]})
        self.assertLessEqual(set(others), left)
        self.assertEqual(len(left), 5)

    def test_two_backups_are_kept_unless_zero_asks_for_all(self):
        folder = f"/data/garlic/backups/{TITLE}/all"
        for n in (1, 2, 3):
            put(f"{folder}/2020010{n}-000000_{TITLE}_all_enc.zip", b"x")
        self.assertNotIn("error", api("/api/settings/cloud", {"backup_targets": {"keep_last": 0, "local": {"enabled": True}}}))
        self.assertTrue(self.backup("local")["last_ok"])
        self.assertEqual(len(os.listdir(folder)), 4)
        self.configure()  # says nothing about keep_last
        self.assertEqual(api("/api/settings/cloud")["config"]["backup_targets"]["keep_last"], 2)
        put(f"{SAVES}/sdimg_SLOT1", b"changed")
        time.sleep(1.1)  # names carry the time in seconds
        self.assertTrue(self.backup("local")["last_ok"])
        self.assertEqual(len(os.listdir(folder)), 2)

    def test_a_nearly_full_drive_is_left_alone(self):
        put("/data/test/no_space", b"")
        self.configure()
        job = self.backup("local")
        self.assertFalse(job["last_ok"], job)
        self.assertIn("Not enough free space", job["last_error"])
        self.assertEqual(self.zips(), [])

    def test_other_websites_cannot_change_the_queue_or_log(self):
        for path in ("/api/queue/run", "/api/queue/stop", "/api/queue/retry", "/api/log", "/api/history/clear"):
            self.assertIn("error", self.post(path, b"x", {}), path)
        self.assertEqual(self.queue()["items"], [])

    def test_browser_messages_appear_in_the_shared_log(self):
        self.post("/api/log", b"first line 100%s\nsecond line")
        log = str(call("/api/log"))
        self.assertIn("[browser] first line 100%s", log)
        self.assertIn("[browser] second line", log)

    # ── logs ────────────────────────────────────────────────────

    def test_log_follows_a_backup_from_start_to_finish(self):
        self.configure(self.ftp())
        self.backup("ftp")
        log = str(call("/api/log"))
        for text in (f"Backup job started: {TITLE}", "Packaging 2 file(s)", "ZIP ready:",
                     f"Upload of {TITLE} to FTP (127.0.0.1) started, attempt 1",
                     f"Upload of {TITLE} to FTP 127.0.0.1 done", "backup job finished"):
            self.assertIn(text, log)

    def test_log_explains_a_failed_backup_and_survives_a_restart(self):
        server = self.ftp(fail=True)
        self.configure(server)
        self.backup("ftp")
        for _ in range(2):
            log = call("/api/log")
            self.assertIn(f"backup of {TITLE} to 127.0.0.1, attempt 3 of 3", log)
            self.assertIn("550 disk full", log)
            self.assertIn("ERROR backup job ended", log)
            self.processes[-1].kill()
            self.processes[-1].wait()
            self.start()

    def test_log_names_the_request_that_failed(self):
        self.assertIn("error", api("/api/editor/open?name=secret-name"))
        log = call("/api/log")
        self.assertIn('ERROR GET /api/editor/open -> {"error"', log)
        self.assertNotIn("secret-name", log)

    def test_a_crash_leaves_a_stack_trace(self):
        self.processes[-1].send_signal(signal.SIGSEGV)
        self.processes[-1].wait(10)
        self.start()
        log = call("/api/log")
        self.assertIn("CRASH: signal 11 (invalid memory access)", log)
        self.assertIn("called from 0x", log)

    # ── linking Google Drive ────────────────────────────────────

    def google(self, answers):
        """A fake Google. answers: {path suffix: [(status, body), ...]}; the last one repeats."""
        seen = []
        server = socket.create_server(("127.0.0.1", 0))
        put("/data/test/google_port", str(server.getsockname()[1]).encode())

        def serve():
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn:
                    raw = conn.recv(8192)
                    head, _, body = raw.partition(b"\r\n\r\n")
                    length = int(head.split(b"Content-Length: ")[1].split(b"\r\n")[0])
                    while len(body) < length:
                        body += conn.recv(8192)
                    request = (head + b"\r\n\r\n" + body).decode()
                    seen.append(request)
                    url = request.split()[1].split("?")[0]
                    queue = next(v for k, v in answers.items() if url.endswith(k))
                    status, body = queue.pop(0) if len(queue) > 1 else queue[0]
                    conn.sendall(f"HTTP/1.1 {status} x\r\n\r\n{json.dumps(body)}".encode())

        def close():
            server.shutdown(socket.SHUT_RDWR)
            server.close()

        threading.Thread(target=serve, daemon=True).start()
        self.servers.append(types.SimpleNamespace(close=close))
        return seen

    def google_call(self, path, body=None, header=True):
        request = urllib.request.Request(f"{BASE}/api/google/{path}", method="POST",
                                         data=json.dumps(body or {}).encode(),
                                         headers={"X-PManager-Request": "1"} if header else {})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def finish_link(self):
        return wait_for(lambda: (r := self.google_call("link/poll"))["state"] != "pending" and r, "the link")

    def test_linking_google_saves_the_token_and_creates_a_folder(self):
        seen = self.google({
            "/device/code": [(200, {"device_code": "dev-1", "user_code": "ABCD-EFGH", "interval": 1,
                                    "expires_in": 600, "verification_url": "https://www.google.com/device"})],
            "/token": [(428, {"error": "authorization_pending"}),
                       (200, {"refresh_token": "1//refresh", "access_token": "ya29.access"})],
            "/drive/v3/files": [(200, {"id": "folder123"})],
            "/revoke": [(200, {})],
        })
        started = self.google_call("link/start", {"client_id": "abc.apps", "client_secret": "s3cr&t"})
        self.assertEqual((started["state"], started["user_code"]), ("pending", "ABCD-EFGH"))
        self.assertEqual(self.finish_link(), {"state": "linked"})
        self.assertIn("scope=https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fdrive.file", seen[0])
        self.assertIn("client_secret=s3cr%26t", seen[1])
        self.assertIn("Authorization: Bearer ya29.access", seen[-1])
        with open("/data/garlic/cloud.json") as handle:
            drive = json.load(handle)["google_drive"]
        self.assertEqual((drive["refresh_token"], drive["folder_id"], drive["client_secret"]),
                         ("1//refresh", "folder123", "s3cr&t"))
        self.assertNotIn("1//refresh", call("/api/settings/cloud"))
        self.assertEqual(self.google_call("unlink"), {"state": "none"})
        self.assertIn("token=1%2F%2Frefresh", seen[-1])
        with open("/data/garlic/cloud.json") as handle:
            self.assertEqual(json.load(handle)["google_drive"]["refresh_token"], "")

    def test_linking_google_reports_refusals(self):
        self.google({
            "/device/code": [(401, {"error": "invalid_client"}),
                             (200, {"device_code": "d", "user_code": "U", "interval": 1,
                                    "expires_in": 600, "verification_url": "https://www.google.com/device"})],
            "/token": [(403, {"error": "access_denied"})],
        })
        client = {"client_id": "abc", "client_secret": "def"}
        self.assertIn("invalid_client", self.google_call("link/start", client)["error"])
        self.assertEqual(self.google_call("link/start", client)["state"], "pending")
        self.assertIn("denied", self.finish_link()["error"])
        self.assertEqual(self.google_call("link/start", client, header=False)["error"], "Request refused")

    # ── launching through Payload Manager ───────────────────────

    def payload_manager(self, reply, old=None):
        """`old` is the /loadpayload answer of a version without /api/v1."""
        seen = []
        server = socket.create_server(("127.0.0.1", 8084))

        def close():
            server.shutdown(socket.SHUT_RDWR)  # wakes accept(), which frees the port
            server.close()

        self.servers.append(types.SimpleNamespace(close=close))

        def serve():
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn:
                    seen.append(conn.recv(4096).decode())
                    if old is None:
                        body = json.dumps(reply)
                    else:
                        body = old if seen[-1].startswith("POST /loadpayload:") else "404 Not Found\n"
                    conn.sendall(("HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n" + body).encode())

        threading.Thread(target=serve, daemon=True).start()
        return seen

    def launch(self, slot, headers):
        request = urllib.request.Request(f"{BASE}/api/pldmgr/launch?slot={slot}", data=b"",
                                         method="POST", headers=headers)
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def test_launch_is_passed_to_payload_manager(self):
        seen = self.payload_manager({"ok": True})
        self.assertEqual(self.launch("repo%2Fftpsrv%401a", {"X-PManager-Request": "1"}), {"ok": True})
        self.assertTrue(seen[0].startswith("POST /api/v1/launch?slot=repo/ftpsrv@1a HTTP/1.0\r\n"), seen[0])
        self.assertIn("\r\nX-PLDMGR-Request: 1\r\n", seen[0])

    def test_launch_works_with_an_older_payload_manager(self):
        seen = self.payload_manager(None, old="OK")
        self.assertEqual(self.launch("repo%2Fftpsrv%401a", {"X-PManager-Request": "1"}), {"ok": True})
        self.assertTrue(seen[-1].startswith("POST /loadpayload:repo/ftpsrv@1a HTTP/1.0\r\n"), seen[-1])
        self.assertIn("X-PLDMGR-Request: 1", seen[-1])

    def test_a_launch_the_older_payload_manager_refuses_is_reported_and_logged(self):
        self.payload_manager(None, old="Failed to launch payload\n")
        self.assertFalse(self.launch("repo%2Fx", {"X-PManager-Request": "1"})["ok"])
        self.assertIn("Failed to launch payload", str(call("/api/log")))

    def test_launch_refuses_other_websites_and_header_injection(self):
        seen = self.payload_manager({"ok": True})
        self.assertFalse(self.launch("repo%2Fx", {})["ok"])
        self.assertEqual(seen, [])
        self.launch("a%0D%0AEvil%3A%201", {"X-PManager-Request": "1"})
        self.assertNotIn("\r\nEvil", seen[0])

    # ── automatic backup when a game closes ─────────────────────

    def play(self, change):
        put("/data/test/running", f"42 {TITLE}".encode())
        wait_for(lambda: f"watching {TITLE}" in call("/api/log"), "the watcher to see the game")
        if change:
            self.saves["sdimg_SLOT1"] = os.urandom(400_000)
            put(f"{SAVES}/sdimg_SLOT1", self.saves["sdimg_SLOT1"])
            self.expected[f"{TITLE}/{UID}/sdimg_SLOT1"] = self.saves["sdimg_SLOT1"]
        os.remove("/data/test/running")

    def test_closing_a_game_backs_up_its_changed_save(self):
        server = self.ftp()
        self.configure(server, auto=True)
        self.play(change=True)
        wait_for(lambda: server.files and not self.job()["running"], "the automatic backup")
        self.assertEqual(self.stored(server), self.expected)

    def test_closing_a_game_without_changes_uploads_nothing(self):
        server = self.ftp()
        self.configure(server, auto=True)
        self.play(change=False)
        wait_for(lambda: f"no save changes for {TITLE}" in call("/api/log"), "the watcher's decision")
        self.assertEqual(server.files, {})

    def test_automatic_backup_still_works_after_rest_mode(self):
        server = self.ftp()
        self.configure(server, auto=True)
        self.processes[0].send_signal(signal.SIGCONT)
        wait_for(lambda: "resumed; rescanned" in call("/api/log") or "resumed, rescanned" in call("/api/log"),
                 "the resume handling")
        self.play(change=True)
        wait_for(lambda: server.files and not self.job()["running"], "the automatic backup")
        self.assertEqual(self.stored(server), self.expected)

    # ── stopping and replacing the server ───────────────────────

    def test_stop_waits_for_the_running_upload(self):
        server = self.ftp(delay=3)
        self.configure(server)
        api(f"/api/cloud/upload_title?id={TITLE}&target=ftp")
        wait_for(lambda: server.logins, "the upload to begin")
        self.assertTrue(api("/api/shutdown")["ok"])
        self.assertEqual(self.processes[0].wait(timeout=30), 0)
        self.assertEqual(self.stored(server), self.expected)

    def test_starting_a_new_copy_replaces_the_old_one(self):
        old = self.processes[0]
        new = self.start()
        self.assertEqual(old.wait(timeout=30), 0)
        self.assertIsNone(new.poll())


PS4 = "CUSA00005"
PS4_SAVES = f"/user/home/{UID}/savedata/{PS4}"
KEY = bytes(range(96))


class SaveSafetyTest(BackendTest):
    """Opening, editing, importing and deleting saves must never cost one."""

    def setUp(self):
        super().setUp()
        self.path = self.add_save("A")

    def add_save(self, slot, folder=PS4_SAVES, title=PS4, progress=b"old progress"):
        path = f"{folder}/sdimg_{slot}"
        put(path, image({"game.dat": progress, "memory.dat": b"m", "sce_sys/param.sfo": make_sfo(title, slot)}))
        put(f"{folder}/{slot}.bin", KEY)
        return path

    def on(self, route, path, more=""):
        return api(f"/api/{route}?save={urllib.parse.quote(path, safe='')}{more}")

    def open(self, path=None):
        opened = self.on("mount", path or self.path)
        self.assertNotIn("error", opened)

    def write(self, content, name="game.dat"):
        return self.raw(f"/api/write_file?name={name}", base64.b64encode(content))

    def raw(self, path, body, length=None):
        """POST that can promise more bytes than it sends."""
        with socket.create_connection(("127.0.0.1", 8082), timeout=20) as conn:
            conn.sendall(f"POST {path} HTTP/1.1\r\nX-PManager-Request: 1\r\n"
                         f"Content-Length: {length or len(body)}\r\n\r\n".encode() + body)
            conn.shutdown(socket.SHUT_WR)
            reply = b"".join(iter(lambda: conn.recv(65536), b""))
        return json.loads(reply.split(b"\r\n\r\n", 1)[1])

    def recovered(self):
        folder = "/data/garlic/recovered"
        return {n: read(f"{folder}/{n}") for n in os.listdir(folder)} if os.path.isdir(folder) else {}

    def no_leftovers(self, folder=PS4_SAVES):
        self.assertEqual([n for n in os.listdir(folder) if n.startswith(".")], [])

    def upload_import(self, progress=b"imported", slot="A"):
        self.assertEqual(self.raw("/api/upload_key", KEY[::-1]), {"ok": True})
        blob = image({"game.dat": progress, "sce_sys/param.sfo": make_sfo(PS4, slot)})
        reply = self.raw("/api/import_encrypted?ps4=1&uid=" + UID, blob)
        self.assertTrue(reply.get("ok"), reply)

    # ── keep last N, with several users ─────────────────────────

    def test_keep_last_never_deletes_another_users_backups(self):
        other = "20000000"
        put(f"/user/home/{other}/savedata_prospero/{TITLE}/sdimg_SLOT1", b"theirs")
        self.assertNotIn("error", api("/api/settings/cloud",
                                      {"backup_targets": {"keep_last": 1, "local": {"enabled": True}}}))
        for uid in (UID, other):
            self.assertEqual(api(f"/api/cloud/upload_title?id={TITLE}&uid={uid}&target=local"), {"ok": True})
            wait_for(lambda: not self.job()["running"], "the backup job")
            self.assertTrue(self.job()["last_ok"], self.job())
            time.sleep(1.1)
        for uid in (UID, other):
            folder = f"/data/garlic/backups/{TITLE}/{uid}"
            self.assertEqual(len(os.listdir(folder)), 1, uid)
        self.assertIn(b"theirs", unzip(read(f"{folder}/{os.listdir(folder)[0]}")).values())

    # ── opening and closing ─────────────────────────────────────

    def test_looking_at_a_save_never_changes_it(self):
        before = read(self.path), os.stat(self.path).st_mtime_ns, os.stat(self.path).st_ino
        self.open()
        self.assertIn("game.dat", call("/api/files"))
        self.assertEqual(api("/api/unmount"), {"ok": True})
        self.assertEqual((read(self.path), os.stat(self.path).st_mtime_ns, os.stat(self.path).st_ino), before)

    def test_newer_progress_survives_a_save_left_open(self):
        self.open()
        newer = image({"game.dat": b"newer"})
        put(self.path, newer)
        self.configure()
        self.assertTrue(self.backup("local")["last_ok"])  # closes the open save
        self.assertEqual(read(self.path), newer)

    def test_edits_reach_the_installed_save(self):
        os.chmod(self.path, 0o640)
        self.open()
        self.assertEqual(self.write(b"edited")["size"], 6)
        self.assertTrue(self.raw("/api/patch_file?name=game.dat&offset=0", base64.b64encode(b"E"))["ok"])
        self.assertTrue(self.raw("/api/upload_file?name=memory.dat", b"uploaded")["ok"])
        self.assertEqual(api("/api/unmount"), {"ok": True})
        files = in_image(read(self.path))
        self.assertEqual((files["game.dat"], files["memory.dat"]), (b"Edited", b"uploaded"))
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o640)
        self.no_leftovers()

    def test_every_other_way_to_edit_reaches_the_installed_save(self):
        self.open()
        self.assertTrue(api("/api/delete_file?name=game.dat")["ok"])
        self.assertEqual(api("/api/unmount"), {"ok": True})
        self.assertNotIn("game.dat", in_image(read(self.path)))
        self.open()
        self.assertTrue(api("/api/editor/open?name=memory.dat")["ok"])
        self.assertTrue(self.raw("/api/editor/patch?offset=0", b"X")["ok"])
        self.assertTrue(api("/api/editor/save")["ok"])
        self.assertEqual(api("/api/unmount"), {"ok": True})
        self.assertEqual(in_image(read(self.path))["memory.dat"], b"X")
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr("memory.dat", b"from zip")
        self.open()
        self.assertEqual(self.raw("/api/upload", packed.getvalue()), {"files": 1})
        self.assertEqual(api("/api/unmount"), {"ok": True})
        self.assertEqual(in_image(read(self.path))["memory.dat"], b"from zip")

    def test_edits_never_replace_progress_the_game_saved_meanwhile(self):
        self.open()
        self.write(b"edited")
        newer = image({"game.dat": b"newer"})
        put(self.path, newer)
        self.assertIn("saved again", api("/api/unmount")["error"])
        self.assertEqual(read(self.path), newer)
        kept = self.recovered()
        self.assertEqual([in_image(v)["game.dat"] for n, v in kept.items() if not n.endswith(".bin")], [b"edited"])
        self.assertIn(KEY, kept.values())
        self.assertEqual(api("/api/unmount"), {"ok": True, "already_unmounted": True})

    def test_edits_wait_outside_while_the_game_runs(self):
        before = read(self.path)
        self.open()
        self.write(b"edited")
        put("/data/test/running", f"7 {PS4}".encode())
        self.assertIn("is running", api("/api/unmount")["error"])
        self.assertEqual(read(self.path), before)
        self.assertEqual(len(self.recovered()), 2)

    def test_a_full_drive_costs_neither_the_save_nor_the_edits(self):
        before = read(self.path)
        self.open()
        self.write(b"edited")
        put("/data/test/no_space", b"")
        self.assertIn("Not enough free space", api("/api/unmount")["error"])
        self.assertEqual(read(self.path), before)
        self.assertIn(b"edited", [in_image(v)["game.dat"] for n, v in self.recovered().items() if not n.endswith(".bin")])
        self.no_leftovers()

    def test_exports_leave_the_saves_alone(self):
        second = self.add_save("B")
        put("/mnt/usb0/x", b"")
        def state():
            return [(read(p), os.stat(p).st_mtime_ns, os.stat(p).st_ino) for p in (self.path, second)]
        before = state()
        self.assertTrue(self.on("dump_usb", self.path, "&usb=0")["ok"])
        self.assertEqual(read(f"/mnt/usb0/PS5/SAVEDATA/GARLIC/{PS4}/sdimg_A/game.dat"), b"old progress")
        self.assertEqual(api(f"/api/dump_title_dec_usb?id={PS4}&usb=0")["copied"], 2)
        with urllib.request.urlopen(f"{BASE}/api/export_title_dec?id={PS4}", timeout=10) as reply:
            self.assertIn(b"old progress", unzip(reply.read()).values())
        self.assertEqual(state(), before)

    # ── the right save ──────────────────────────────────────────

    def test_delete_removes_the_named_save_even_after_the_list_changed(self):
        listed = [s["path"] for s in api("/api/saves")["saves"]]
        self.assertIn(self.path, listed)
        self.add_save("0", folder=f"/user/home/{UID}/savedata/CUSA00001", title="CUSA00001")
        self.assertEqual(self.on("delete_save", self.path), {"ok": True})
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(set(s["path"] for s in api("/api/saves")["saves"]),
                         set(listed) - {self.path} | {f"/user/home/{UID}/savedata/CUSA00001/sdimg_0"})
        left = len(api("/api/saves")["saves"])
        for query in ("idx=0", f"save={urllib.parse.quote(self.path)}", ""):
            self.assertIn("error", api("/api/delete_save?" + query), query)
        self.assertEqual(len(api("/api/saves")["saves"]), left)

    def test_a_deleted_save_does_not_come_back_when_it_was_open(self):
        self.open()
        self.write(b"edited")
        self.assertEqual(self.on("delete_save", self.path), {"ok": True})
        self.assertFalse(os.path.exists(self.path))

    # ── names stay inside the save ──────────────────────────────

    def test_file_names_cannot_leave_the_save(self):
        put("/data/garlic/private", b"private")
        self.open()
        for name in ("../garlic/private", "..%2Fgarlic%2Fprivate", "sce_sys/../../garlic/private",
                     "/data/garlic/private", "./../garlic/private", ""):
            for route in ("read_file", "download_file", "editor/open", "delete_file"):
                self.assertIn("error", call(f"/api/{route}?name={name}")[:40], (route, name))
            self.assertEqual(api("/api/file_exists?name=" + name), {"exists": False})
            for route in ("write_file", "patch_file", "upload_file"):
                self.assertIn("error", self.raw(f"/api/{route}?name={name}", b"QUFB"), (route, name))
        self.assertEqual(read("/data/garlic/private"), b"private")
        self.assertEqual(api("/api/file_exists?name=sce_sys%2Fparam.sfo"), {"exists": True})

    def test_other_websites_cannot_change_saves(self):
        quoted = urllib.parse.quote(self.path)
        for route in (f"mount?save={quoted}", f"delete_save?save={quoted}", f"delete_title?id={PS4}", "unmount",
                      "import_finish", "delete_file?name=game.dat"):
            with urllib.request.urlopen(f"{BASE}/api/{route}", timeout=10) as reply:
                self.assertIn(b"Request refused", reply.read(), route)
        self.assertTrue(os.path.exists(self.path))

    # ── uploads ─────────────────────────────────────────────────

    def test_an_upload_never_overwrites_an_open_image(self):
        for _ in range(2):
            self.upload_import()
        blob = image({"game.dat": b"x", "sce_sys/param.sfo": make_sfo(PS4, "A")})
        for route in ("decrypt_upload?ps4=1&name=A", f"resign?ps4=1&uid={UID}&aid=1122334455667788"):
            for _ in range(2):
                self.raw("/api/upload_key", KEY)
                self.raw("/api/" + route, blob)
        self.assertFalse(os.path.exists("/data/test/image_abuse"))
        self.upload_import()
        put("/data/test/unmount_fails", b"")
        self.assertIn("could not close", self.raw("/api/import_encrypted?ps4=1", blob)["error"])
        os.remove("/data/test/unmount_fails")
        api("/api/unmount")
        self.assertFalse(os.path.exists("/data/test/image_abuse"))

    def test_a_cut_off_upload_is_refused(self):
        blob = image({"game.dat": b"x", "sce_sys/param.sfo": make_sfo(PS4, "A")})
        for route in ("import_encrypted?ps4=1", "resign?ps4=1&aid=1122334455667788", "decrypt_upload?ps4=1"):
            self.raw("/api/upload_key", KEY)
            reply = self.raw("/api/" + route, blob, length=len(blob) + 5000)
            self.assertIn("Upload", reply.get("error", ""), route)
        self.assertEqual(api("/api/unmount"), {"ok": True, "already_unmounted": True})

    def test_an_upload_without_its_key_does_not_use_an_older_key(self):
        self.upload_import()
        blob = image({"game.dat": b"x", "sce_sys/param.sfo": make_sfo(PS4, "A")})
        self.assertIn("Mount failed", self.raw("/api/import_encrypted?ps4=1", blob)["error"])

    # ── routes that use up a temporary image ────────────────────

    def test_an_installed_save_is_never_used_up(self):
        before = read(self.path)
        self.open()
        for route in ("download_new?name=x", f"import_finish?uid={UID}", f"import_finish?uid={UID}&force=1"):
            self.assertIn("error", api("/api/" + route), route)
        self.assertEqual(api("/api/unmount"), {"ok": True})
        self.assertEqual(read(self.path), before)

    # ── imports ─────────────────────────────────────────────────

    def test_import_replaces_the_save_and_its_key(self):
        self.upload_import()
        self.assertTrue(api(f"/api/import_finish?uid={UID}").get("ok"))
        self.assertEqual(in_image(read(self.path))["game.dat"], b"imported")
        self.assertEqual(read(f"{PS4_SAVES}/A.bin"), KEY[::-1])
        self.no_leftovers()

    def test_a_failed_import_leaves_the_installed_save(self):
        before = read(self.path)
        for cause, content, message in (("no_space", b"", "Not enough free space"),
                                        ("running", f"7 {PS4}".encode(), "is running")):
            self.upload_import()
            put("/data/test/" + cause, content)
            self.assertIn(message, api(f"/api/import_finish?uid={UID}")["error"])
            os.remove("/data/test/" + cause)
            self.assertEqual((read(self.path), read(f"{PS4_SAVES}/A.bin")), (before, KEY))
            self.no_leftovers()

    def test_usb_imports_install_each_save_and_leave_the_drive_alone(self):
        folder = f"/mnt/usb0/PS5/SAVEDATA/GARLIC/{PS4}"
        usb = {slot: self.add_save(slot, folder=folder, progress=f"usb {slot}".encode()) for slot in "ABC"}
        before = {p: read(p) for p in usb.values()}
        api("/api/saves")
        put("/data/test/no_space", b"")
        installed = read(self.path)
        self.assertIn("Not enough", self.on("import_usb_save", usb["A"], f"&uid={UID}")["error"])
        self.assertEqual(read(self.path), installed)
        os.remove("/data/test/no_space")
        for path in usb.values():
            reply = self.on("import_usb_save", path, f"&uid={UID}")
            self.assertTrue(reply.get("ok"), reply)
        for slot in "ABC":
            self.assertEqual(in_image(read(f"{PS4_SAVES}/sdimg_{slot}"))["game.dat"], f"usb {slot}".encode())
        self.assertEqual({p: read(p) for p in usb.values()}, before)
        self.assertIn("error", self.on("import_usb_save", self.path))
        self.no_leftovers()


def load_tests(loader, tests, pattern):
    """PM_SHARD=1/4 runs every fourth test; run.sh runs the shards side by side."""
    part, parts = map(int, os.environ.get("PM_SHARD", "0/1").split("/"))
    # SaveSafetyTest borrows BackendTest's helpers, not its tests.
    every = [test for group in tests for test in group if test._testMethodName in type(test).__dict__]
    return unittest.TestSuite(every[part::parts])


if __name__ == "__main__":
    unittest.main(verbosity=2)
