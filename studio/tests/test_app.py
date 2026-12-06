"""스레드 관리실 studio/app.py 테스트.

실행:  python3 -m unittest discover -s tests -v
"""

import base64
import importlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

STUDIO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if STUDIO_DIR not in sys.path:
    sys.path.insert(0, STUDIO_DIR)

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class FakeResp:
    def __init__(self, status=200, payload=None, text_body=None):
        self.status_code = status
        self._payload = payload
        self.text = text_body if text_body is not None else json.dumps(payload or {})

    @property
    def ok(self):
        return self.status_code < 400

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class StudioBase(unittest.TestCase):
    passcode = "1234"
    env_key = None

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="studio-test-")
        os.environ["DATA_DIR"] = self.tmp
        os.environ["STUDIO_PASSCODE"] = self.passcode
        if self.env_key:
            os.environ["UPLIKA_API_KEY"] = self.env_key
        else:
            os.environ.pop("UPLIKA_API_KEY", None)

        sys.modules.pop("app", None)
        self.studio = importlib.import_module("app")
        self.studio._fails.clear()
        self.studio.init_db()
        self.studio.app.config["TESTING"] = True
        self.client = self.studio.app.test_client()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        os.environ.pop("DATA_DIR", None)

    # -- helpers -------------------------------------------------------
    def login(self):
        return self.client.post("/login", data={"passcode": self.passcode})

    def api(self, method, path, **kw):
        headers = kw.pop("headers", {})
        headers.setdefault("X-Studio-Passcode", self.passcode)
        return getattr(self.client, method)(path, headers=headers, **kw)

    def make_account(self, account_id="conn_1", handle="@tester", workspace_id=""):
        conn = sqlite3.connect(self.studio.DB_PATH)
        conn.execute(
            "INSERT OR REPLACE INTO accounts (id, handle, display_name, status, enabled, missing_json,"
            " workspace_id, updated_at) VALUES (?, ?, ?, 'active', 1, '{}', ?, '')",
            (account_id, handle, "테스터", workspace_id),
        )
        conn.commit()
        conn.close()
        return account_id

    def save_flow(self, **over):
        body = {
            "account_id": self.make_account(),
            "title": "테스트",
            "mode": "exact",
            "root_content": "오늘의 집냄새 팁",
            "replies": [{"content": "이어지는 댓글 1", "media_id": None}],
            "schedule_note": "",
        }
        body.update(over)
        res = self.api("post", "/api/flows", json=body)
        self.assertEqual(res.status_code, 200, res.data)
        payload = res.get_json()
        self.assertTrue(payload["ok"], payload)
        return payload["flow"]

    def add_media(self, media_id="abcdef0123456789"):
        filename = media_id + ".png"
        os.makedirs(self.studio.UPLOAD_DIR, exist_ok=True)
        with open(os.path.join(self.studio.UPLOAD_DIR, filename), "wb") as fh:
            fh.write(PNG_1PX)
        conn = sqlite3.connect(self.studio.DB_PATH)
        conn.execute(
            "INSERT INTO media (id, filename, mime, bytes, created_at) VALUES (?, ?, 'image/png', ?, '')",
            (media_id, filename, len(PNG_1PX)),
        )
        conn.commit()
        conn.close()
        return media_id


# ---------------------------------------------------------------- 인증


class TestPasscodeGate(StudioBase):

    def test_page_redirects_to_login(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res.headers["Location"])

    def test_api_returns_401_json(self):
        res = self.client.get("/api/load")
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.get_json()["error"], "locked")

    def test_login_page_is_clean_and_noindex(self):
        res = self.client.get("/login")
        self.assertEqual(res.status_code, 200)
        body = res.get_data(as_text=True)
        self.assertIn("비밀번호", body)
        self.assertIn("noindex", body)

    def test_wrong_passcode_rejected(self):
        res = self.client.post("/login", data={"passcode": "0000"})
        self.assertEqual(res.status_code, 401)
        self.assertIn("맞지 않아요", res.get_data(as_text=True))

    def test_right_passcode_opens_session(self):
        res = self.login()
        self.assertEqual(res.status_code, 302)
        res = self.client.get("/api/load")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["ok"])

    def test_header_auth_works(self):
        res = self.client.get("/api/load", headers={"X-Studio-Passcode": self.passcode})
        self.assertEqual(res.status_code, 200)

    def test_bad_header_auth_rejected(self):
        res = self.client.get("/api/load", headers={"X-Studio-Passcode": "nope"})
        self.assertEqual(res.status_code, 401)

    def test_json_login_sets_session(self):
        res = self.client.post("/api/login", json={"passcode": self.passcode})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.get_json()["ok"])
        self.assertEqual(self.client.get("/api/load").status_code, 200)

    def test_lockout_after_repeated_failures(self):
        for _ in range(self.studio.MAX_FAILS):
            self.client.post("/login", data={"passcode": "x"})
        res = self.client.post("/login", data={"passcode": self.passcode})
        self.assertEqual(res.status_code, 429)
        # 다른 IP는 영향 없음
        res = self.client.post(
            "/login", data={"passcode": self.passcode}, environ_base={"REMOTE_ADDR": "10.0.0.9"}
        )
        self.assertEqual(res.status_code, 302)

    def test_logout_clears_session(self):
        self.login()
        self.client.post("/api/logout")
        self.assertEqual(self.client.get("/api/load").status_code, 401)

    def test_open_mode_warns_on_screen(self):
        os.environ["STUDIO_PASSCODE"] = ""
        sys.modules.pop("app", None)
        studio = importlib.import_module("app")
        studio.init_db()
        client = studio.app.test_client()
        payload = client.get("/api/load").get_json()
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["passcodeSet"])


# ---------------------------------------------------------------- 보관함


class TestFlowCrud(StudioBase):

    def setUp(self):
        super().setUp()
        self.login()

    def test_create_read_update_delete(self):
        flow = self.save_flow()
        self.assertEqual(flow["status"], "ready")
        self.assertEqual(flow["reply_count"], 1)
        self.assertEqual(flow["account_handle"], "@tester")

        loaded = self.client.get("/api/load").get_json()
        self.assertEqual(len(loaded["flows"]), 1)
        self.assertEqual(loaded["flows"][0]["id"], flow["id"])

        res = self.api("post", "/api/flows", json={"id": flow["id"], "status": "posted"})
        self.assertEqual(res.get_json()["flow"]["status"], "posted")
        self.assertEqual(res.get_json()["flow"]["root_content"], "오늘의 집냄새 팁")

        res = self.api("delete", "/api/flows/%d" % flow["id"])
        self.assertTrue(res.get_json()["ok"])
        self.assertEqual(len(self.client.get("/api/load").get_json()["flows"]), 0)

    def test_unknown_account_rejected(self):
        res = self.api("post", "/api/flows", json={"account_id": "nope", "root_content": "x", "replies": []})
        self.assertEqual(res.get_json()["error"], "no_account")

    def test_bad_mode_rejected(self):
        self.make_account()
        res = self.api("post", "/api/flows", json={"account_id": "conn_1", "root_content": "x",
                                                   "replies": [], "mode": "wild"})
        self.assertEqual(res.get_json()["error"], "bad_mode")

    def test_delete_missing_flow_404(self):
        res = self.api("delete", "/api/flows/999")
        self.assertEqual(res.status_code, 404)

    def test_empty_replies_are_dropped(self):
        flow = self.save_flow(replies=[{"content": "  "}, {"content": "남는 댓글"}])
        self.assertEqual(flow["reply_count"], 1)
        self.assertEqual(flow["replies"][0]["content"], "남는 댓글")

    def test_account_settings_saved(self):
        self.make_account()
        res = self.api("post", "/api/accounts/conn_1",
                       json={"concept": "집냄새 팁", "schedule_time": "07:30", "enabled": False})
        payload = res.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["account"]["concept"], "집냄새 팁")
        self.assertEqual(payload["account"]["enabled"], 0)

    def test_bad_time_rejected(self):
        self.make_account()
        res = self.api("post", "/api/accounts/conn_1", json={"schedule_time": "25:00"})
        self.assertEqual(res.get_json()["error"], "bad_time")

    # -- 1.2.0 보관함 카드의 발행 계정 변경 ---------------------------

    def test_switch_flow_account(self):
        flow = self.save_flow()
        other = self.make_account("conn_2", "helthy105")
        res = self.api("patch", "/api/flows/%d/account" % flow["id"], json={"account_id": other})
        payload = res.get_json()
        self.assertTrue(payload["ok"], payload)
        self.assertTrue(payload["changed"])
        self.assertFalse(payload["published"])
        self.assertEqual(payload["flow"]["account_id"], other)
        self.assertEqual(payload["flow"]["account_handle"], "helthy105")
        self.assertEqual(payload["account"]["handle"], "helthy105")

        stored = [f for f in self.client.get("/api/load").get_json()["flows"] if f["id"] == flow["id"]][0]
        self.assertEqual(stored["account_handle"], "helthy105")
        self.assertEqual(stored["reply_count"], 1)
        self.assertEqual(stored["root_content"], "오늘의 집냄새 팁")

    def test_switch_flow_account_put_and_post_aliases(self):
        flow = self.save_flow()
        other = self.make_account("conn_2", "helthy105")
        res = self.api("put", "/api/flows/%d/account" % flow["id"], json={"account_id": other})
        self.assertTrue(res.get_json()["ok"], res.get_json())
        res = self.api("post", "/api/flows/%d/account" % flow["id"], json={"account_id": "conn_1"})
        self.assertTrue(res.get_json()["ok"], res.get_json())
        self.assertEqual(res.get_json()["flow"]["account_handle"], "@tester")

    def test_switch_flow_account_same_value_is_noop(self):
        flow = self.save_flow()
        payload = self.api("patch", "/api/flows/%d/account" % flow["id"],
                           json={"account_id": flow["account_id"]}).get_json()
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["changed"])

    def test_switch_flow_account_unknown_account(self):
        flow = self.save_flow()
        res = self.api("patch", "/api/flows/%d/account" % flow["id"], json={"account_id": "nope"})
        self.assertEqual(res.get_json()["error"], "no_account")

    def test_switch_flow_account_missing_account_id(self):
        flow = self.save_flow()
        res = self.api("patch", "/api/flows/%d/account" % flow["id"], json={})
        self.assertEqual(res.get_json()["error"], "missing_account")

    def test_switch_flow_account_missing_flow_404(self):
        self.make_account()
        res = self.api("patch", "/api/flows/9999/account", json={"account_id": "conn_1"})
        self.assertEqual(res.status_code, 404)

    def test_switch_flow_account_refused_while_publishing(self):
        flow = self.save_flow()
        other = self.make_account("conn_2", "helthy105")
        conn = sqlite3.connect(self.studio.DB_PATH)
        conn.execute("UPDATE flows SET status = 'publishing' WHERE id = ?", (flow["id"],))
        conn.commit()
        conn.close()
        res = self.api("patch", "/api/flows/%d/account" % flow["id"], json={"account_id": other})
        self.assertEqual(res.get_json()["error"], "busy")
        stored = [f for f in self.client.get("/api/load").get_json()["flows"] if f["id"] == flow["id"]][0]
        self.assertEqual(stored["account_id"], "conn_1")

    def test_switch_flow_account_marks_published_flow(self):
        flow = self.save_flow()
        other = self.make_account("conn_2", "helthy105")
        self.api("post", "/api/flows", json={"id": flow["id"], "status": "posted"})
        payload = self.api("patch", "/api/flows/%d/account" % flow["id"],
                           json={"account_id": other}).get_json()
        self.assertTrue(payload["changed"])
        self.assertTrue(payload["published"])
        self.assertEqual(payload["flow"]["status"], "posted")

    def test_switch_flow_account_requires_login(self):
        flow = self.save_flow()
        anon = self.studio.app.test_client()
        res = anon.patch("/api/flows/%d/account" % flow["id"], json={"account_id": "conn_1"})
        self.assertEqual(res.status_code, 401)


# ---------------------------------------------------------------- 업리카 키


class TestApiKey(StudioBase):

    def setUp(self):
        super().setUp()
        self.login()

    def test_load_never_leaks_key(self):
        self.api("post", "/api/settings", json={"apiKey": "sk_" + "a" * 60})
        body = self.client.get("/api/load").get_data(as_text=True)
        self.assertNotIn("sk_", body)
        self.assertNotIn("aaaa", body)
        self.assertTrue(self.client.get("/api/load").get_json()["hasApiKey"])

    def test_bad_key_format_rejected(self):
        res = self.api("post", "/api/settings", json={"apiKey": "short"})
        self.assertEqual(res.get_json()["error"], "bad_key")

    def test_env_key_wins_and_blocks_overwrite(self):
        os.environ["UPLIKA_API_KEY"] = "sk_" + "b" * 60
        try:
            importlib.reload(self.studio)
            studio = self.studio
            studio.init_db()
            client = studio.app.test_client()
            payload = client.get("/api/load", headers={"X-Studio-Passcode": self.passcode}).get_json()
            self.assertEqual(payload["keySource"], "env")
            self.assertTrue(payload["hasApiKey"])
            self.assertTrue(payload["envKeySet"])
            self.assertEqual(payload["uplikaConnectUrl"], "https://uplika.com/dashboard/connections")
        finally:
            os.environ.pop("UPLIKA_API_KEY", None)

    def test_saved_key_overrides_env_and_can_revert(self):
        """1.2.0: 화면에서 넣은 키가 환경 변수 키를 덮어쓸 수 있어요."""
        os.environ["UPLIKA_API_KEY"] = "sk_" + "b" * 60
        try:
            importlib.reload(self.studio)
            studio = self.studio
            studio.init_db()
            client = studio.app.test_client()
            hdr = {"X-Studio-Passcode": self.passcode}

            res = client.post("/api/settings", headers=hdr, json={"apiKey": "sk_" + "c" * 60})
            body = res.get_json()
            self.assertTrue(body["ok"], body)
            self.assertEqual(body["keySource"], "saved")
            self.assertTrue(body["overridesEnv"])
            self.assertEqual(client.get("/api/load", headers=hdr).get_json()["keySource"], "saved")

            res = client.delete("/api/settings", headers=hdr).get_json()
            self.assertTrue(res["ok"])
            self.assertEqual(res["keySource"], "env")
            self.assertTrue(res["hasApiKey"])
            self.assertEqual(client.get("/api/load", headers=hdr).get_json()["keySource"], "env")
        finally:
            os.environ.pop("UPLIKA_API_KEY", None)

    def test_load_reports_version_1_2_0(self):
        payload = self.client.get("/api/load").get_json()
        self.assertEqual(payload["version"], "1.2.0")

    def test_sync_zero_channels_returns_connect_hint(self):
        self.api("post", "/api/settings", json={"apiKey": "sk_" + "d" * 60})
        fake = FakeResp(200, {"data": [], "next": {"action": "connect_channel",
                                                     "url": "https://uplika.com/dashboard/connections",
                                                     "message": "No channel is connected yet."}})
        with mock.patch.object(self.studio.requests, "get", return_value=fake):
            payload = self.api("post", "/api/accounts/sync", json={}).get_json()
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["synced"], 0)
        self.assertEqual(payload["next"]["action"], "connect_channel")
        self.assertIn("uplika.com", payload["next"]["url"])
        self.assertEqual(payload["accounts"], [])

    def test_sync_zero_channels_without_next_still_points_to_connect(self):
        self.api("post", "/api/settings", json={"apiKey": "sk_" + "e" * 60})
        with mock.patch.object(self.studio.requests, "get", return_value=FakeResp(200, {"data": []})):
            payload = self.api("post", "/api/accounts/sync", json={}).get_json()
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["synced"], 0)
        self.assertEqual(payload["next"]["url"], "https://uplika.com/dashboard/connections")

    def test_sync_without_key(self):
        res = self.api("post", "/api/accounts/sync", json={})
        self.assertEqual(res.get_json()["error"], "no_key")


# ---------------------------------------------------------------- 사진


class TestMedia(StudioBase):

    def setUp(self):
        super().setUp()
        self.login()

    def test_png_upload_and_serve(self):
        data_url = "data:image/png;base64," + base64.b64encode(PNG_1PX).decode()
        res = self.api("post", "/api/media", json={"dataUrl": data_url, "filename": "a.png"})
        payload = res.get_json()
        self.assertTrue(payload["ok"], payload)
        got = self.client.get("/api/media/" + payload["id"],
                              headers={"X-Studio-Passcode": self.passcode})
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.mimetype, "image/png")

    def test_gif_rejected(self):
        data_url = "data:image/gif;base64," + base64.b64encode(b"GIF89a" + b"0" * 40).decode()
        res = self.api("post", "/api/media", json={"dataUrl": data_url})
        self.assertEqual(res.get_json()["error"], "bad_image")

    def test_bad_media_id_404(self):
        res = self.client.get("/api/media/zzzz", headers={"X-Studio-Passcode": self.passcode})
        self.assertEqual(res.status_code, 404)


# ---------------------------------------------------------------- 발행


class TestPublish(StudioBase):

    def setUp(self):
        super().setUp()
        self.login()
        self.api("post", "/api/settings", json={"apiKey": "sk_" + "e" * 60})
        self.studio.PUBLISH_POLL_SECONDS = 0

    def fake_ok(self, post_payload=None, published=True):
        calls = {"presign": 0, "put": 0, "complete": 0, "post": 0, "get": 0}

        def fake_post(url, **kw):
            if url.endswith("/media/presign"):
                calls["presign"] += 1
                return FakeResp(201, {"id": "med_up_1", "uploadUrl": "https://storage.example/x",
                                      "contentType": "image/png"})
            if url.endswith("/complete"):
                calls["complete"] += 1
                return FakeResp(200, {"id": "med_up_1"})
            if url.endswith("/v1/posts"):
                calls["post"] += 1
                return FakeResp(202, post_payload or {
                    "id": "post_1", "status": "publishing",
                    "targets": [{"platform": "threads", "status": "publishing"}],
                })
            raise AssertionError("unexpected POST " + url)

        def fake_put(url, **kw):
            calls["put"] += 1
            assert url == "https://storage.example/x"
            assert kw["data"] == PNG_1PX
            return FakeResp(200, {})

        def fake_get(url, **kw):
            calls["get"] += 1
            if "/posts/" in url:
                return FakeResp(200, {
                    "id": "post_1", "status": "published",
                    "targets": [{"platform": "threads", "status": "published",
                                 "externalId": "1789", "url": "https://www.threads.net/@tester/post/abc"}],
                })
            raise AssertionError("unexpected GET " + url)

        return calls, mock.patch.object(self.studio.requests, "post", side_effect=fake_post), \
            mock.patch.object(self.studio.requests, "put", side_effect=fake_put), \
            mock.patch.object(self.studio.requests, "get", side_effect=fake_get)

    def test_publish_chain_success(self):
        flow = self.save_flow(replies=[{"content": "댓글 하나"}, {"content": "댓글 둘"}])
        calls, p_post, p_put, p_get = self.fake_ok()
        with p_post as post, p_put, p_get:
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
            sent = post.call_args_list[-1].kwargs["json"]
        payload = res.get_json()
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["status"], "posted")
        self.assertEqual(payload["url"], "https://www.threads.net/@tester/post/abc")
        self.assertEqual(sent["accountIds"], ["conn_1"])
        self.assertEqual([i["content"] for i in sent["threadItems"]],
                         ["오늘의 집냄새 팁", "댓글 하나", "댓글 둘"])
        self.assertEqual(calls["post"], 1)
        self.assertEqual(calls["get"], 1)

        stored = self.client.get("/api/load").get_json()["flows"][0]
        self.assertEqual(stored["status"], "posted")
        self.assertEqual(stored["post_id"], "post_1")
        self.assertEqual(stored["published_url"], "https://www.threads.net/@tester/post/abc")
        self.assertEqual(stored["publish_error"], "")

    def test_single_post_sends_content_not_thread_items(self):
        flow = self.save_flow(replies=[])
        calls, p_post, p_put, p_get = self.fake_ok()
        with p_post as post, p_put, p_get:
            self.api("post", "/api/flows/%d/publish" % flow["id"])
            sent = post.call_args_list[-1].kwargs["json"]
        self.assertEqual(sent["content"], "오늘의 집냄새 팁")
        self.assertNotIn("threadItems", sent)

    def test_media_goes_through_presign_put_complete(self):
        media_id = self.add_media()
        flow = self.save_flow(root_media_id=media_id, replies=[])
        calls, p_post, p_put, p_get = self.fake_ok()
        with p_post as post, p_put, p_get:
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
            sent = post.call_args_list[-1].kwargs["json"]
        self.assertTrue(res.get_json()["ok"])
        self.assertEqual((calls["presign"], calls["put"], calls["complete"]), (1, 1, 1))
        self.assertEqual(sent["mediaIds"], ["med_up_1"])

    def test_publish_failure_is_recorded(self):
        flow = self.save_flow(replies=[])
        _, p_post, p_put, p_get = self.fake_ok()

        def fake_get(url, **kw):
            return FakeResp(200, {"id": "post_1", "status": "failed", "targets": [
                {"platform": "threads", "status": "failed",
                 "error": {"code": "permission", "message": "답글 권한이 없어요"}}]})

        with p_post, p_put, mock.patch.object(self.studio.requests, "get", side_effect=fake_get):
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        payload = res.get_json()
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "publish_failed")
        self.assertIn("답글 권한", payload["message"])
        stored = self.client.get("/api/load").get_json()["flows"][0]
        self.assertEqual(stored["status"], "failed")
        self.assertIn("답글 권한", stored["publish_error"])

    def test_still_publishing_returns_publishing(self):
        flow = self.save_flow(replies=[])

        def fake_post(url, **kw):
            return FakeResp(202, {"id": "post_9", "status": "publishing",
                                  "targets": [{"status": "publishing"}]})

        def fake_get(url, **kw):
            return FakeResp(200, {"id": "post_9", "status": "publishing",
                                  "targets": [{"status": "publishing"}]})

        with mock.patch.object(self.studio.requests, "post", side_effect=fake_post), \
                mock.patch.object(self.studio.requests, "get", side_effect=fake_get):
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        payload = res.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "publishing")
        stored = self.client.get("/api/load").get_json()["flows"][0]
        self.assertEqual(stored["status"], "publishing")
        self.assertEqual(stored["post_id"], "post_9")

        # 나중에 '상태 확인'으로 마무리
        def done_get(url, **kw):
            return FakeResp(200, {"id": "post_9", "status": "published", "targets": [
                {"status": "published", "url": "https://www.threads.net/@tester/post/z"}]})

        with mock.patch.object(self.studio.requests, "get", side_effect=done_get):
            res = self.api("post", "/api/flows/%d/check" % flow["id"])
        self.assertEqual(res.get_json()["status"], "posted")
        self.assertEqual(self.client.get("/api/load").get_json()["flows"][0]["status"], "posted")

    def test_api_key_rejected_by_uplika(self):
        flow = self.save_flow(replies=[])
        with mock.patch.object(self.studio.requests, "post",
                               return_value=FakeResp(401, {"message": "invalid api key"})):
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        payload = res.get_json()
        self.assertEqual(payload["error"], "auth")
        self.assertEqual(self.client.get("/api/load").get_json()["flows"][0]["status"], "failed")

    def test_network_error_marks_failed(self):
        import requests as real_requests
        flow = self.save_flow(replies=[])
        with mock.patch.object(self.studio.requests, "post",
                               side_effect=real_requests.ConnectionError("boom")):
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        self.assertEqual(res.get_json()["error"], "network")
        self.assertEqual(self.client.get("/api/load").get_json()["flows"][0]["status"], "failed")

    def test_too_long_root_rejected_before_network(self):
        flow = self.save_flow(root_content="가" * 501, replies=[])
        with mock.patch.object(self.studio.requests, "post") as post:
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        self.assertEqual(res.get_json()["error"], "too_long")
        post.assert_not_called()

    def test_publish_requires_key(self):
        self.studio.delete_setting("uplika_api_key")
        flow = self.save_flow(replies=[])
        res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        self.assertEqual(res.get_json()["error"], "no_key")

    def test_publish_missing_flow_404(self):
        res = self.api("post", "/api/flows/777/publish")
        self.assertEqual(res.status_code, 404)

    def test_check_without_post(self):
        flow = self.save_flow(replies=[])
        res = self.api("post", "/api/flows/%d/check" % flow["id"])
        self.assertEqual(res.get_json()["error"], "no_post")

    def test_double_publish_blocked(self):
        flow = self.save_flow(replies=[])
        self.studio._begin_publish(flow["id"])
        try:
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
            self.assertEqual(res.get_json()["error"], "busy")
        finally:
            self.studio._end_publish(flow["id"])
        # 잠금이 풀리면 다시 된다
        calls, p_post, p_put, p_get = self.fake_ok()
        with p_post, p_put, p_get:
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        self.assertTrue(res.get_json()["ok"])

    def test_post_sent_but_poll_fails_stays_publishing(self):
        flow = self.save_flow(replies=[])

        def fake_post(url, **kw):
            return FakeResp(202, {"id": "post_5", "status": "publishing",
                                  "targets": [{"status": "publishing"}]})

        with mock.patch.object(self.studio.requests, "post", side_effect=fake_post), \
                mock.patch.object(self.studio.requests, "get",
                                  return_value=FakeResp(401, {"message": "token expired"})):
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        payload = res.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "publishing")
        stored = self.client.get("/api/load").get_json()["flows"][0]
        self.assertEqual(stored["status"], "publishing")
        self.assertEqual(stored["post_id"], "post_5")
        self.assertIn("확인 필요", stored["publish_error"])

    def test_publish_requires_login(self):
        flow = self.save_flow(replies=[])
        fresh = self.studio.app.test_client()
        res = fresh.post("/api/flows/%d/publish" % flow["id"])
        self.assertEqual(res.status_code, 401)


# ------------------------------------------------------- 여러 장·인용 메모


class TestMultipleMediaAndQuote(StudioBase):

    def setUp(self):
        super().setUp()
        self.login()

    def test_multi_images_and_quote_round_trip(self):
        ids = [self.add_media("aaaaaaaaaaaaaaa1"), self.add_media("aaaaaaaaaaaaaaa2")]
        flow = self.save_flow(
            root_media_ids=ids,
            replies=[{"content": "댓글1", "media_ids": ids, "quote": "@x 2026-10-27 대표님 글"}],
        )
        self.assertEqual(flow["root_media_ids"], ids)
        self.assertEqual(flow["root_media_id"], ids[0])
        self.assertEqual(flow["root_media_urls"], ["api/media/" + i for i in ids])
        self.assertEqual(flow["replies"][0]["media_ids"], ids)
        self.assertEqual(flow["replies"][0]["quote"], "@x 2026-10-27 대표님 글")
        loaded = self.client.get("/api/load").get_json()["flows"][0]
        self.assertEqual(loaded["replies"][0]["media_ids"], ids)
        self.assertEqual(loaded["replies"][0]["quote"], "@x 2026-10-27 대표님 글")

    def test_legacy_single_media_still_works(self):
        mid = self.add_media("bbbbbbbbbbbbbbb1")
        flow = self.save_flow(root_media_id=mid, replies=[{"content": "x", "media_id": mid}])
        self.assertEqual(flow["root_media_ids"], [mid])
        self.assertEqual(flow["replies"][0]["media_ids"], [mid])

    def test_bad_media_id_in_list_rejected(self):
        self.make_account()
        res = self.api("post", "/api/flows", json={
            "account_id": "conn_1", "root_content": "x", "replies": [],
            "root_media_ids": ["zzz"]})
        self.assertEqual(res.get_json()["error"], "bad_media")

    def test_publish_sends_every_media_id(self):
        self.api("post", "/api/settings", json={"apiKey": "sk_" + "f" * 60})
        self.studio.PUBLISH_POLL_SECONDS = 0
        ids = [self.add_media("ccccccccccccccc1"), self.add_media("ccccccccccccccc2")]
        flow = self.save_flow(root_media_ids=ids, replies=[{"content": "댓글", "media_ids": ids}])
        calls = {"presign": 0}

        def fake_post(url, **kw):
            if url.endswith("/media/presign"):
                calls["presign"] += 1
                return FakeResp(201, {"id": "med_up_%d" % calls["presign"],
                                      "uploadUrl": "https://storage.example/x",
                                      "contentType": "image/png"})
            if url.endswith("/complete"):
                return FakeResp(200, {})
            if url.endswith("/v1/posts"):
                return FakeResp(200, {"id": "post_1", "status": "published", "targets": [
                    {"status": "published", "url": "https://www.threads.net/@tester/post/abc"}]})
            raise AssertionError("unexpected POST " + url)

        with mock.patch.object(self.studio.requests, "post", side_effect=fake_post) as post_mock, \
                mock.patch.object(self.studio.requests, "put", return_value=FakeResp(200, {})), \
                mock.patch.object(self.studio.requests, "get",
                                  return_value=FakeResp(200, {"id": "post_1", "status": "published",
                                                              "targets": [{"status": "published"}]})):
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        self.assertTrue(res.get_json()["ok"], res.get_json())
        self.assertEqual(calls["presign"], 2)
        sent = post_mock.call_args_list[-1].kwargs["json"]
        self.assertEqual(len(sent["threadItems"][0]["mediaIds"]), 2)
        self.assertEqual(len(sent["threadItems"][1]["mediaIds"]), 2)


# ---------------------------------------------------------- 수동 계정


class TestManualAccount(StudioBase):

    def setUp(self):
        super().setUp()
        self.login()

    def create(self, handle):
        return self.api("post", "/api/accounts/manual", json={"handle": handle}).get_json()

    def save_for(self, aid, **over):
        body = {"account_id": aid, "title": "테스트", "mode": "exact", "root_content": "본문",
                "replies": [], "schedule_note": ""}
        body.update(over)
        payload = self.api("post", "/api/flows", json=body).get_json()
        self.assertTrue(payload["ok"], payload)
        return payload["flow"]

    def test_create_and_save_draft(self):
        payload = self.create("@elephant.9__9")
        self.assertTrue(payload["ok"], payload)
        self.assertTrue(payload["account"]["id"].startswith("manual_"))
        self.assertEqual(payload["account"]["handle"], "elephant.9__9")
        flow = self.save_for(payload["account"]["id"], root_content="초안")
        self.assertEqual(flow["account_handle"], "elephant.9__9")

    def test_bad_handle_rejected(self):
        self.assertEqual(self.create("한글아이디")["error"], "bad_handle")

    def test_duplicate_handle_rejected(self):
        self.create("dup.one")
        self.assertEqual(self.create("DUP.one")["error"], "dup_handle")

    def test_publish_refused_for_manual_account(self):
        aid = self.create("notyet")["account"]["id"]
        flow = self.save_for(aid, root_content="초안")
        self.api("post", "/api/settings", json={"apiKey": "sk_" + "g" * 60})
        res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        self.assertEqual(res.get_json()["error"], "not_connected")

    def test_delete_blocked_while_used(self):
        aid = self.create("useme")["account"]["id"]
        self.save_for(aid)
        self.assertEqual(self.api("delete", "/api/accounts/" + aid).get_json()["error"], "in_use")
        self.assertEqual(len(self.client.get("/api/load").get_json()["accounts"]), 1)

    def test_delete_unused_manual_account(self):
        aid = self.create("unused")["account"]["id"]
        self.assertTrue(self.api("delete", "/api/accounts/" + aid).get_json()["ok"])
        self.assertEqual(self.client.get("/api/load").get_json()["accounts"], [])

    def test_sync_turns_manual_into_real_account(self):
        aid = self.create("elephant.9__9")["account"]["id"]
        self.save_for(aid)
        self.api("post", "/api/settings", json={"apiKey": "sk_" + "h" * 60})
        fake = FakeResp(200, {"data": [{"id": "acc_real_1", "handle": "elephant.9__9",
                                        "displayName": "이사", "status": "active"}]})
        with mock.patch.object(self.studio.requests, "get", return_value=fake):
            res = self.api("post", "/api/accounts/sync", json={})
        payload = res.get_json()
        self.assertTrue(payload["ok"], payload)
        self.assertEqual([a["id"] for a in payload["accounts"]], ["acc_real_1"])
        stored = self.client.get("/api/load").get_json()["flows"][0]
        self.assertEqual(stored["account_id"], "acc_real_1")


class TestMultiWorkspace(StudioBase):
    """업리카 계정 하나에 워크스페이스가 여러 개일 때 (x-uplika-workspace)."""

    def setUp(self):
        super().setUp()
        self.login()
        self.api("post", "/api/settings", json={"apiKey": "sk_" + "m" * 60})

    def workspace_required(self):
        return FakeResp(400, {"error": {
            "code": "workspace_required",
            "message": "This account has more than one workspace. Say which one, then try again: "
                       "sheep._baby_ (ws_sheep), helthy105 (ws_hel)",
            "workspaces": [
                {"id": "ws_sheep", "name": "sheep._baby_", "slug": "bb-is-good", "channels": 1},
                {"id": "ws_hel", "name": "helthy105", "slug": "bb-is-good-2", "channels": 1},
            ],
        }})

    def fake_get(self, url, **kw):
        ws = (kw.get("headers") or {}).get("x-uplika-workspace")
        if not ws:
            return self.workspace_required()
        if ws == "ws_hel":
            return FakeResp(200, {"data": [{"id": "conn_hel", "handle": "helthy105",
                                            "displayName": "헬씨", "status": "active",
                                            "expiresInDays": 59}]})
        if ws == "ws_sheep":
            return FakeResp(200, {"data": [{"id": "conn_sheep", "handle": "sheep._baby_",
                                            "displayName": "쉽새끼", "status": "active"}]})
        return self.workspace_required()

    def test_sync_imports_every_workspace(self):
        with mock.patch.object(self.studio.requests, "get", side_effect=self.fake_get):
            payload = self.api("post", "/api/accounts/sync", json={}).get_json()
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["synced"], 2)
        by_handle = {a["handle"]: a for a in payload["accounts"]}
        self.assertEqual(set(by_handle), {"helthy105", "sheep._baby_"})
        self.assertEqual(by_handle["helthy105"]["workspace_id"], "ws_hel")
        self.assertEqual(by_handle["sheep._baby_"]["workspace_id"], "ws_sheep")
        self.assertEqual([w["id"] for w in payload["workspaces"]], ["ws_sheep", "ws_hel"])

        stored = {a["handle"]: a for a in self.client.get("/api/load").get_json()["accounts"]}
        self.assertEqual(stored["helthy105"]["workspace_id"], "ws_hel")

    def test_sync_moves_manual_draft_to_workspace_account(self):
        aid = self.api("post", "/api/accounts/manual", json={"handle": "helthy105"}).get_json()["account"]["id"]
        flow = self.save_flow(account_id=aid, replies=[])
        with mock.patch.object(self.studio.requests, "get", side_effect=self.fake_get):
            payload = self.api("post", "/api/accounts/sync", json={}).get_json()
        self.assertTrue(payload["ok"], payload)
        stored = [f for f in self.client.get("/api/load").get_json()["flows"] if f["id"] == flow["id"]][0]
        self.assertEqual(stored["account_id"], "conn_hel")
        self.assertEqual(stored["account_handle"], "helthy105")
        self.assertEqual(stored["account_display_name"], "헬씨")

    def test_account_missing_from_key_is_marked_kept_while_used(self):
        self.make_account("conn_old", "@gone")
        flow = self.save_flow(account_id="conn_old", replies=[])
        with mock.patch.object(self.studio.requests, "get", side_effect=self.fake_get):
            payload = self.api("post", "/api/accounts/sync", json={}).get_json()
        self.assertTrue(payload["ok"], payload)
        accounts = {a["id"]: a for a in payload["accounts"]}
        self.assertIn("conn_old", accounts)
        self.assertEqual(accounts["conn_old"]["health"], "missing_in_key")

        res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        self.assertEqual(res.get_json()["error"], "not_connected")

    def test_account_missing_from_key_is_deleted_when_unused(self):
        self.make_account("conn_old", "@gone")
        with mock.patch.object(self.studio.requests, "get", side_effect=self.fake_get):
            payload = self.api("post", "/api/accounts/sync", json={}).get_json()
        self.assertNotIn("conn_old", [a["id"] for a in payload["accounts"]])


class TestWorkspacePublish(StudioBase):

    def setUp(self):
        super().setUp()
        self.login()
        self.api("post", "/api/settings", json={"apiKey": "sk_" + "e" * 60})
        self.studio.PUBLISH_POLL_SECONDS = 0

    def test_publish_and_check_send_workspace_header(self):
        media_id = self.add_media()
        flow = self.save_flow(account_id=self.make_account("conn_hel", "helthy105", "ws_hel"),
                              root_media_id=media_id, replies=[{"content": "댓글"}])
        seen = []

        def fake_post(url, **kw):
            seen.append((url, kw.get("headers") or {}))
            if url.endswith("/media/presign"):
                return FakeResp(201, {"id": "med_up_1", "uploadUrl": "https://storage.example/x",
                                      "contentType": "image/png"})
            if url.endswith("/complete"):
                return FakeResp(200, {"id": "med_up_1"})
            if url.endswith("/v1/posts"):
                return FakeResp(202, {"id": "post_1", "status": "published", "targets": [
                    {"platform": "threads", "status": "published",
                     "url": "https://www.threads.net/@helthy105/post/abc"}]})
            raise AssertionError("unexpected POST " + url)

        def fake_get(url, **kw):
            seen.append((url, kw.get("headers") or {}))
            return FakeResp(200, {"id": "post_1", "status": "published", "targets": [
                {"platform": "threads", "status": "published"}]})

        with mock.patch.object(self.studio.requests, "post", side_effect=fake_post), \
                mock.patch.object(self.studio.requests, "put", return_value=FakeResp(200, {})), \
                mock.patch.object(self.studio.requests, "get", side_effect=fake_get):
            res = self.api("post", "/api/flows/%d/publish" % flow["id"])
        payload = res.get_json()
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["status"], "posted")
        self.assertTrue(seen)
        for url, headers in seen:
            self.assertEqual(headers.get("x-uplika-workspace"), "ws_hel", url)
            self.assertTrue(str(headers.get("Authorization")).startswith("Bearer "), url)

        with mock.patch.object(self.studio.requests, "get", side_effect=fake_get):
            checked = self.api("post", "/api/flows/%d/check" % flow["id"])
        self.assertEqual(checked.get_json()["status"], "posted")
        self.assertEqual(seen[-1][1].get("x-uplika-workspace"), "ws_hel")

    def test_account_without_workspace_sends_no_header(self):
        flow = self.save_flow(replies=[])
        seen = []

        def fake_post(url, **kw):
            seen.append((url, kw.get("headers") or {}))
            return FakeResp(202, {"id": "post_1", "status": "published", "targets": [
                {"platform": "threads", "status": "published"}]})

        with mock.patch.object(self.studio.requests, "post", side_effect=fake_post):
            self.api("post", "/api/flows/%d/publish" % flow["id"])
        self.assertNotIn("x-uplika-workspace", seen[-1][1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
