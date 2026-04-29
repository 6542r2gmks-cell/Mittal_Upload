from __future__ import annotations

import imaplib
import logging
from datetime import UTC, datetime

LOGGER = logging.getLogger(__name__)


class IMAPClient:
    def __init__(self, host: str, port: int, username: str, password: str):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.client: imaplib.IMAP4_SSL | None = None

    def __enter__(self) -> "IMAPClient":
        self.client = imaplib.IMAP4_SSL(self.host, self.port)
        self.client.login(self.username, self.password)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.client is None:
            return
        try:
            self.client.logout()
        except Exception:
            LOGGER.debug("IMAP logout failed", exc_info=True)

    def list_folders(self) -> list[str]:
        if self.client is None:
            raise RuntimeError("IMAP client is not connected")
        status, data = self.client.list()
        if status != "OK":
            raise RuntimeError("Failed to list IMAP folders")
        folders = []
        for item in data:
            if item is None:
                continue
            text = item.decode(errors="ignore")
            folders.append(text.rsplit(' "/" ', 1)[-1].strip('"'))
        return folders

    def _select(self, folder: str, readonly: bool = True) -> None:
        if self.client is None:
            raise RuntimeError("IMAP client is not connected")
        status, _ = self.client.select(folder, readonly=readonly)
        if status != "OK":
            raise RuntimeError(f"Failed to select IMAP folder: {folder}")

    def search_uids(self, folder: str, last_uid: str | None = None, since: str | None = None) -> list[str]:
        if self.client is None:
            raise RuntimeError("IMAP client is not connected")
        self._select(folder, readonly=True)
        try:
            if last_uid:
                status, data = self.client.uid("SEARCH", None, f"UID {int(last_uid) + 1}:*")
            elif since:
                dt = datetime.strptime(since, "%Y-%m-%d")
                status, data = self.client.uid("SEARCH", None, "SINCE", dt.strftime("%d-%b-%Y"))
            else:
                status, data = self.client.uid("SEARCH", None, "ALL")
        except imaplib.IMAP4.error:
            LOGGER.warning("UID search failed, falling back to SEARCH")
            if since:
                dt = datetime.strptime(since, "%Y-%m-%d")
                status, data = self.client.search(None, "SINCE", dt.strftime("%d-%b-%Y"))
            else:
                status, data = self.client.search(None, "ALL")
        if status != "OK":
            raise RuntimeError("Failed to search IMAP folder")
        return [item for item in data[0].decode().split() if item]

    def fetch_message(self, uid: str) -> bytes | None:
        if self.client is None:
            raise RuntimeError("IMAP client is not connected")
        status, data = self.client.uid("FETCH", uid, "(RFC822)")
        if status != "OK":
            LOGGER.warning("Failed to fetch uid=%s", uid)
            return None
        for item in data:
            if isinstance(item, tuple) and len(item) > 1:
                return item[1]
        return None

    def append_draft(self, folder: str, message_bytes: bytes) -> None:
        if self.client is None:
            raise RuntimeError("IMAP client is not connected")
        result = self.client.append(
            folder,
            r"(\Draft)",
            imaplib.Time2Internaldate(datetime.now(UTC)),
            message_bytes,
        )
        if result[0] != "OK":
            raise RuntimeError(f"Failed to append draft to {folder}")

    def clear_folder(self, folder: str) -> int:
        if self.client is None:
            raise RuntimeError("IMAP client is not connected")
        self._select(folder, readonly=False)
        status, data = self.client.search(None, "ALL")
        if status != "OK":
            raise RuntimeError(f"Failed to search IMAP folder: {folder}")
        uids = [item for item in data[0].decode().split() if item]
        if not uids:
            return 0
        for uid in uids:
            store_status, _ = self.client.store(uid, "+FLAGS", r"(\Deleted)")
            if store_status != "OK":
                raise RuntimeError(f"Failed to mark IMAP message deleted in {folder}")
        expunge_status, _ = self.client.expunge()
        if expunge_status != "OK":
            raise RuntimeError(f"Failed to expunge IMAP folder: {folder}")
        return len(uids)
