"""Lightweight Guangya cloud drive share-transfer client."""

from __future__ import annotations

import re
import time
from typing import Dict, List, Optional, Tuple

import requests


_GUANGYA_SHARE_URL_RE = re.compile(
    r"https?://(?:www\.)?guangyapan\.com/\S+",
    re.IGNORECASE,
)


class GuangyaAuthError(RuntimeError):
    """Raised when Guangya rejects the configured account token."""


class ClientGuangya:
    API_BASE = "https://api.guangyapan.com"
    LEGACY_API_BASE = "https://api.guangyapan.com/nd.bizuserres.s/v1"
    ACCOUNT_API_BASE = "https://account.guangyapan.com"
    CLIENT_ID = "aMe-8VSlkrbQXpUR"

    def __init__(self, access_token: str = "", refresh_token: str = "", timeout: int = 30):
        self.access_token = str(access_token or "").strip()
        self.refresh_token_value = str(refresh_token or "").strip()
        self.timeout = max(5, int(timeout or 30))
        self.session = requests.Session()
        self.session.headers.update({
            "accept": "application/json, text/plain, */*",
            "content-type": "application/json",
            "origin": "https://www.guangyapan.com",
            "referer": "https://www.guangyapan.com/",
            "user-agent": (
                "Mozilla/5.0 (compatible; tg-file-monitor/Guangya; "
                "+https://github.com/yinfox/tg-file-monitor)"
            ),
            "did": "tg-file-monitor",
            "dt": "4",
        })
        self._set_access_token(self.access_token)

    def _set_access_token(self, access_token: str) -> None:
        self.access_token = str(access_token or "").strip()
        if self.access_token:
            self.session.headers["authorization"] = f"Bearer {self.access_token}"
        else:
            self.session.headers.pop("authorization", None)

    @staticmethod
    def extract_share_link(text: str) -> str:
        if not text:
            return ""
        m = _GUANGYA_SHARE_URL_RE.search(str(text))
        if not m:
            return ""
        return m.group(0).rstrip(")>,.;!\"'")

    @staticmethod
    def parse_share_link(link: str) -> Tuple[str, str]:
        raw = str(link or "").strip()
        if not raw:
            return "", ""
        try:
            from urllib.parse import parse_qs, urlparse

            parsed = urlparse(raw)
            query = parse_qs(parsed.query or "")
            code = next((query.get(key, [""])[0] for key in ("code", "pwd", "password") if query.get(key)), "")
            candidates = []
            for key in ("shareId", "share_id", "id"):
                if query.get(key):
                    candidates.append(query[key][0])
            for source in (parsed.fragment or "", parsed.path or ""):
                if not source:
                    continue
                m = re.search(r"(?:^|/)(?:s|share)/([0-9A-Za-z_-]{8,})", source)
                if m:
                    candidates.append(m.group(1))
                part = source.rstrip("/").rsplit("/", 1)[-1]
                if part:
                    candidates.append(part)
            for candidate in candidates:
                candidate = str(candidate or "").strip()
                if re.fullmatch(r"[0-9A-Za-z_-]{8,}", candidate):
                    return candidate, code
        except Exception:
            pass
        return "", ""

    @staticmethod
    def _api_url(path: str) -> str:
        path = str(path or "").strip()
        if path.startswith("http://") or path.startswith("https://"):
            return path
        if path.startswith("/"):
            return f"{ClientGuangya.API_BASE}{path}"
        return f"{ClientGuangya.LEGACY_API_BASE}/{path.lstrip('/')}"

    @staticmethod
    def _public_post(path: str, payload: dict, timeout: int = 30) -> dict:
        resp = requests.post(
            ClientGuangya._api_url(path),
            json=payload,
            timeout=max(5, int(timeout or 30)),
            headers={
                "accept": "application/json, text/plain, */*",
                "content-type": "application/json",
                "origin": "https://www.guangyapan.com",
                "referer": "https://www.guangyapan.com/",
                "user-agent": "Mozilla/5.0 (compatible; tg-file-monitor/Guangya)",
                "did": "tg-file-monitor",
                "dt": "4",
            },
        )
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _is_auth_http_error(exc: Exception) -> bool:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        return status_code in (401, 403)

    @staticmethod
    def _find_token_value(data: dict, keys: Tuple[str, ...]) -> str:
        if not isinstance(data, dict):
            return ""
        for key in keys:
            value = data.get(key)
            if value:
                return str(value).strip()
        for value in data.values():
            if isinstance(value, dict):
                nested = ClientGuangya._find_token_value(value, keys)
                if nested:
                    return nested
        return ""

    def _refresh_access_token(self) -> Tuple[bool, str]:
        if not self.refresh_token_value:
            return False, "未配置光鸭 Refresh Token"
        payload = {
            "client_id": self.CLIENT_ID,
            "grant_type": "refresh_token",
            "refresh_token": self.refresh_token_value,
        }
        try:
            resp = requests.post(
                f"{self.ACCOUNT_API_BASE}/v1/auth/token",
                json=payload,
                timeout=self.timeout,
                headers={
                    "accept": "application/json, text/plain, */*",
                    "content-type": "application/json",
                    "origin": "https://www.guangyapan.com",
                    "referer": "https://www.guangyapan.com/",
                    "user-agent": "Mozilla/5.0 (compatible; tg-file-monitor/Guangya)",
                    "did": "tg-file-monitor",
                    "dt": "4",
                },
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            return False, str(exc)

        access_token = self._find_token_value(data, ("access_token", "accessToken", "token"))
        refresh_token = self._find_token_value(data, ("refresh_token", "refreshToken"))
        if not access_token:
            return False, self._message(data, "刷新接口未返回 Access Token")
        self._set_access_token(access_token)
        if refresh_token:
            self.refresh_token_value = refresh_token
        return True, ""

    def _auth_error_message(self, detail: str = "") -> str:
        if self.refresh_token_value:
            suffix = f"：{detail}" if detail else ""
            return f"光鸭 Access Token 已失效，Refresh Token 自动刷新失败{suffix}；请重新登录光鸭后在网页配置里保存新的 Token。"
        return "光鸭 Access Token 已失效或无权限，请重新登录光鸭后在网页配置里保存新的 Access Token；如能获取 Refresh Token，请一并保存。"

    def _post(self, path: str, payload: dict, *, _retry_auth: bool = True) -> dict:
        resp = self.session.post(
            self._api_url(path),
            json=payload,
            timeout=self.timeout,
        )
        try:
            resp.raise_for_status()
        except requests.HTTPError as exc:
            if _retry_auth and self._is_auth_http_error(exc):
                refreshed, refresh_err = self._refresh_access_token()
                if refreshed:
                    return self._post(path, payload, _retry_auth=False)
                raise GuangyaAuthError(self._auth_error_message(refresh_err)) from exc
            if self._is_auth_http_error(exc):
                raise GuangyaAuthError(self._auth_error_message()) from exc
            raise
        return resp.json()

    def _post_first_available(self, paths: List[str], payload: dict) -> dict:
        last_404: Optional[requests.HTTPError] = None
        for path in paths:
            try:
                return self._post(path, payload)
            except requests.HTTPError as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code == 404:
                    last_404 = exc
                    continue
                raise
        if last_404 is not None:
            raise last_404
        return self._post(paths[-1], payload)

    def fs_files(self, parent_id: str = "", page: int = 0, page_size: int = 100) -> dict:
        payload = {
            "parentId": str(parent_id or ""),
            "page": int(page or 0),
            "pageSize": int(page_size or 100),
            "resType": 2,
            "needSubFolderStat": True,
            "orderBy": 0,
            "sortType": 0,
        }
        return self._post_first_available(
            [
                "/userres/v1/file/get_file_list",
                "file/fs_files",
            ],
            payload,
        )

    @staticmethod
    def _ok(data: dict) -> bool:
        if not isinstance(data, dict):
            return False
        code = data.get("code")
        msg = str(data.get("msg") or "").lower()
        return code in (None, 0, "0") and (not msg or msg == "success")

    @staticmethod
    def _message(data: dict, default: str = "未知错误") -> str:
        if isinstance(data, dict):
            return str(data.get("msg") or data.get("message") or default)
        return default

    @staticmethod
    def _normalize_item(item: dict) -> dict:
        file_id = str(item.get("fileId") or item.get("id") or "").strip()
        name = str(item.get("fileName") or item.get("name") or file_id).strip()
        size = item.get("fileSize", item.get("size", 0))
        res_type = item.get("resType")
        is_dir = bool(item.get("isDir") or item.get("is_dir") or res_type == 2)
        return {
            "id": file_id,
            "name": name,
            "size": size,
            "is_dir": is_dir,
            "raw": item,
        }

    @staticmethod
    def _folder_name_aliases(name: str) -> set:
        raw = str(name or "").strip()
        aliases = {raw} if raw else set()
        for sep in ("：", ":"):
            if sep in raw:
                tail = raw.rsplit(sep, 1)[-1].strip()
                if tail:
                    aliases.add(tail)
        if raw.startswith("来自"):
            tail = raw[2:].lstrip("：: ").strip()
            if tail:
                aliases.add(tail)
        return aliases

    @staticmethod
    def _extract_items(data: dict) -> List[dict]:
        if not isinstance(data, dict):
            return []
        payload = data.get("data") or {}
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if not isinstance(payload, dict):
            return []
        for key in ("list", "records", "items", "files", "data"):
            items = payload.get(key)
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict)]
        return []

    def resolve_folder_path(self, folder_path: str) -> Tuple[str, str]:
        parts = [
            part.strip()
            for part in re.split(r"[\\/]+", str(folder_path or "").strip().strip("/\\"))
            if part.strip()
        ]
        if not parts:
            return "", "目录路径为空"

        parent_id = ""
        for part in parts:
            part_aliases = self._folder_name_aliases(part)
            data = self.fs_files(parent_id=parent_id)
            if not self._ok(data):
                return "", self._message(data, f"读取目录失败：{part}")
            items = self._extract_items(data)
            matched = None
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                item = self._normalize_item(raw)
                if not item.get("is_dir"):
                    continue
                if self._folder_name_aliases(item.get("name") or "").intersection(part_aliases):
                    matched = item
                    break
            if not matched:
                return "", f"未找到光鸭目录：{'/'.join(parts[:parts.index(part) + 1])}"
            parent_id = matched.get("id") or ""
            if not parent_id:
                return "", f"光鸭目录缺少 ID：{part}"
        return parent_id, ""

    def ensure_folder_path(self, folder_path: str, parent_id: str = "") -> Tuple[str, str]:
        parts = [
            part.strip()
            for part in re.split(r"[\\/]+", str(folder_path or "").strip().strip("/\\"))
            if part.strip()
        ]
        current_parent = str(parent_id or "").strip()
        for part in parts:
            data = self.fs_files(parent_id=current_parent)
            if not self._ok(data):
                return "", self._message(data, f"读取目录失败：{part}")
            matched_id = ""
            part_aliases = self._folder_name_aliases(part)
            for raw in self._extract_items(data):
                item = self._normalize_item(raw)
                if item.get("is_dir") and self._folder_name_aliases(item.get("name") or "").intersection(part_aliases):
                    matched_id = str(item.get("id") or "").strip()
                    break
            if not matched_id:
                created = self._post(
                    "/userres/v1/file/create_dir",
                    {"parentId": current_parent, "dirName": part, "failIfNameExist": True},
                )
                if not self._ok(created) and str(created.get("code")) != "159":
                    return "", self._message(created, f"创建目录失败：{part}")
                payload = created.get("data") if isinstance(created.get("data"), dict) else {}
                matched_id = str(payload.get("fileId") or payload.get("id") or "").strip()
                if not matched_id:
                    refreshed = self.fs_files(parent_id=current_parent)
                    for raw in self._extract_items(refreshed):
                        item = self._normalize_item(raw)
                        if item.get("is_dir") and self._folder_name_aliases(item.get("name") or "").intersection(part_aliases):
                            matched_id = str(item.get("id") or "").strip()
                            break
            if not matched_id:
                return "", f"光鸭目录缺少 ID：{part}"
            current_parent = matched_id
        return current_parent, ""

    def flash_import_file(self, *, parent_id: str, file_name: str, size: int, gcid: str) -> dict:
        if not self.access_token:
            return {"success": False, "message": "未配置光鸭 Access Token"}
        file_name = str(file_name or "").strip()
        gcid = str(gcid or "").strip()
        try:
            file_size = int(size or 0)
        except Exception:
            file_size = 0
        if not file_name or file_size <= 0 or not gcid:
            return {"success": False, "message": "秒传条目缺少文件名、size 或 gcid"}
        task_data = self._post(
            "/userres/v1/get_res_center_token",
            {
                "capacity": 2,
                "name": file_name,
                "res": {"fileSize": file_size},
                "parentId": str(parent_id or "").strip(),
            },
        )
        payload = task_data.get("data") if isinstance(task_data.get("data"), dict) else {}
        task_id = str(payload.get("taskId") or "").strip()
        if not task_id:
            return {"success": False, "message": self._message(task_data, "创建光鸭上传任务失败")}
        flash_data = self._post(
            "/userres/v1/check_can_flash_upload",
            {"taskId": task_id, "gcid": gcid},
        )
        flash_payload = flash_data.get("data") if isinstance(flash_data.get("data"), dict) else {}
        if not bool(flash_payload.get("canFlashUpload")):
            try:
                self._post("/userres/v1/file/delete_upload_task", {"taskIds": [task_id]})
            except Exception:
                pass
            return {"success": False, "not_found": True, "message": "光鸭未命中该 GCID，无法秒传"}
        final_task_id = str(flash_payload.get("taskId") or task_id).strip()
        for _ in range(30):
            status_data = self._post("/userres/v1/file/get_info_by_task_id", {"taskId": final_task_id})
            if isinstance(status_data.get("data"), dict):
                return {"success": True, "message": "光鸭秒传完成", "data": status_data.get("data")}
            if str(status_data.get("code")) not in ("145", "146", "155", "163"):
                return {"success": False, "message": self._message(status_data, "光鸭秒传确认失败")}
            time.sleep(1)
        return {"success": False, "message": "光鸭秒传确认超时"}

    @staticmethod
    def _flash_import_target_path(path: str) -> str:
        """Drop library/year prefixes while keeping the media folder itself."""
        normalized = str(path or "").strip().replace("\\", "/").strip("/")
        parts = [part for part in normalized.split("/") if part]
        for index, part in enumerate(parts[:-1]):
            if re.search(r"\{(?:tmdb|tvdb|imdb)-[^{}]+\}", part, re.IGNORECASE):
                return "/".join(parts[index:])
        return "/".join(parts)

    def import_flash_json(self, entries, *, target_cid: str = "", progress_cb=None) -> dict:
        raw_entries = entries if isinstance(entries, list) else [entries]
        result = {"success": True, "total": 0, "imported": 0, "not_found": 0, "failed": 0, "items": []}
        folder_cache = {"": str(target_cid or "").strip()}
        for position, raw in enumerate(raw_entries, 1):
            if not isinstance(raw, dict):
                result["failed"] += 1
                result["items"].append({"success": False, "message": "条目不是 JSON 对象"})
                if callable(progress_cb):
                    progress_cb({**result, "processed": position, "input_total": len(raw_entries)})
                continue
            result["total"] += 1
            path = self._flash_import_target_path(raw.get("path"))
            file_name = path.rsplit("/", 1)[-1] if path else ""
            folder_path = path.rsplit("/", 1)[0] if "/" in path else ""
            parent_id = folder_cache.get(folder_path)
            if parent_id is None:
                parent_id, folder_err = self.ensure_folder_path(folder_path, parent_id=target_cid)
                if not parent_id and folder_path:
                    result["failed"] += 1
                    result["items"].append({"path": path, "success": False, "message": folder_err})
                    if callable(progress_cb):
                        progress_cb({**result, "processed": position, "input_total": len(raw_entries)})
                    continue
                folder_cache[folder_path] = parent_id
            item_result = self.flash_import_file(
                parent_id=parent_id or target_cid,
                file_name=file_name,
                size=raw.get("size"),
                gcid=raw.get("gcid"),
            )
            result["items"].append({"path": path, **item_result})
            if item_result.get("success"):
                result["imported"] += 1
            elif item_result.get("not_found"):
                result["not_found"] += 1
            else:
                result["failed"] += 1
            if callable(progress_cb):
                progress_cb({**result, "processed": position, "input_total": len(raw_entries)})
        result["success"] = result["failed"] == 0 and result["not_found"] == 0
        return result

    def _share_access_token(self, share_id: str, code: str = "") -> Tuple[str, str]:
        data = self._public_post(
            "/userres/v1/get_share_access_token",
            {"shareId": share_id, "code": code or ""},
            timeout=self.timeout,
        )
        if not self._ok(data):
            return "", self._message(data, "获取分享访问令牌失败")
        token = str((data.get("data") or {}).get("accessToken") or "").strip()
        if not token:
            return "", "获取分享访问令牌失败：接口未返回 accessToken"
        return token, ""

    def _share_files_list(self, access_token: str, parent_id: str = "") -> Tuple[List[dict], str]:
        items = []
        seen = set()
        page = 1
        while True:
            data = self._public_post(
                "/userres/v1/get_share_page_files_list",
                {
                    "accessToken": access_token,
                    "parentId": parent_id or "",
                    "page": page,
                    "pageSize": 100,
                    "orderBy": 0,
                    "sortType": 0,
                },
                timeout=self.timeout,
            )
            if not self._ok(data):
                return [], self._message(data, "获取分享文件列表失败")
            batch = [self._normalize_item(item) for item in self._extract_items(data)]
            if any(not item["id"] for item in batch):
                return [], "分享文件列表缺少文件 ID"
            new_items = [item for item in batch if item["id"] not in seen]
            if batch and not new_items:
                return [], "分享文件列表分页重复，请稍后重试"
            items.extend(new_items)
            seen.update(item["id"] for item in new_items)
            if len(batch) < 100:
                return items, ""
            page += 1

    @staticmethod
    def _safe_folder_name(name: str) -> str:
        # A message title is a single directory, never a relative path.
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', " ", str(name or ""))
        name = re.sub(r"\s+", " ", name).strip(" .")
        return name.encode("utf-8")[:240].decode("utf-8", errors="ignore").rstrip(" .")

    def receive_share_link(
        self,
        link: str,
        target_cid: str = "",
        file_ids: Optional[List[str]] = None,
        accept_all: bool = False,
        folder_name: str = "",
    ) -> dict:
        if not self.access_token:
            return {"success": False, "message": "未配置光鸭 Access Token"}
        target_cid = str(target_cid or "").strip()
        if not target_cid:
            return {"success": False, "message": "未指定光鸭目标目录 ID"}
        share_id, code = self.parse_share_link(link)
        if not share_id:
            return {"success": False, "message": "未识别到有效的光鸭分享 ID"}

        access_token, err = self._share_access_token(share_id, code)
        if err:
            return {"success": False, "message": err}

        selected_ids = [str(item).strip() for item in (file_ids or []) if str(item).strip()]
        folder_name = self._safe_folder_name(folder_name)
        if not selected_ids or folder_name:
            items, err = self._share_files_list(access_token)
            if err:
                return {"success": False, "message": err}
            if not items:
                return {"success": False, "message": "分享文件列表为空"}
            if selected_ids:
                selected_set = set(selected_ids)
                items = [item for item in items if item.get("id") in selected_set]
                if {item.get("id") for item in items} != selected_set:
                    return {"success": False, "message": "所选分享项目已失效，请重新发送链接"}
            elif not accept_all and len(items) > 1:
                return {"success": False, "need_select": True, "items": items, "message": "分享包含多个项目"}
            selected_ids = [item["id"] for item in items if item.get("id")]

        if folder_name:
            # Replace just the shared wrapper directory. Preserve season and
            # other subdirectories, as well as every individual file name.
            if (len(items) == 1 and items[0].get("is_dir") and not re.fullmatch(
                r"(?:S\d{1,2}|Season[ ._-]*\d+|第[一二三四五六七八九十\d]+季)",
                items[0].get("name", "").strip(), re.IGNORECASE,
            )):
                children, err = self._share_files_list(access_token, parent_id=items[0]["id"])
                if err:
                    return {"success": False, "message": err}
                if not children:
                    return {"success": False, "message": "分享文件夹为空，未转存"}
                selected_ids = [item["id"] for item in children if item.get("id")]
            if not selected_ids:
                return {"success": False, "message": "分享文件列表缺少文件 ID"}
            folder_id, err = self.ensure_folder_path(folder_name, parent_id=target_cid)
            if err or not folder_id:
                return {"success": False, "message": err or "创建标题文件夹失败"}
            target_cid = folder_id

        data = self._post(
            "/userres/v1/restore_share",
            {"accessToken": access_token, "fileIds": selected_ids, "parentId": target_cid},
        )
        if not self._ok(data):
            return {"success": False, "message": self._message(data, "光鸭转存失败"), "raw": data}
        return {
            "success": True, "message": "光鸭转存完成", "raw": data,
            "folder_name": folder_name, "target_cid": target_cid,
        }
