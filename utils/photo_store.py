"""
Storage of user photos in a GitHub repository.

Streamlit Cloud erases local files on restart, so photos live on a dedicated branch:

    index.json          all entries plus the current comment
    photos/<id>.jpg     full picture
    thumbs/<id>.jpg     map thumbnail

Never point this at the branch the app is deployed from: Streamlit Cloud redeploys on
every push to it. Each change is one atomic commit made through the Git Data API, and is
retried from the latest state if someone else committed in the meantime.
"""
import base64
import json
import time
from typing import Callable, Dict, Optional

import requests

API = "https://api.github.com"
DEFAULT_BRANCH = "sake-photos"
_ATTEMPTS = 5


class PhotoStoreError(RuntimeError):
    """GitHub could not be read or written."""


def _empty_index() -> dict:
    return {"version": 1, "entries": [], "comment": None}


class GitHubPhotoStore:
    def __init__(self, token: str, repo: str, branch: str = DEFAULT_BRANCH, api: str = API):
        self.branch = branch
        self._base = f"{api}/repos/{repo}"
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    # -- HTTP ---------------------------------------------------------------

    def _request(self, method: str, path: str, ok=(200, 201), raw=False, **kwargs):
        headers = dict(self._headers)
        if raw:
            headers["Accept"] = "application/vnd.github.raw+json"
        try:
            response = requests.request(
                method, f"{self._base}{path}", headers=headers, timeout=30, **kwargs
            )
        except requests.RequestException as e:
            raise PhotoStoreError(f"GitHub is unreachable: {type(e).__name__}") from e
        if response.status_code not in ok:
            try:
                message = response.json().get("message", "")
            except ValueError:
                message = ""
            raise PhotoStoreError(f"GitHub returned {response.status_code} {message}".strip())
        return response

    def _head(self) -> Optional[str]:
        """Latest commit of the photo branch, or None if it does not exist yet."""
        response = self._request("GET", f"/git/ref/heads/{self.branch}", ok=(200, 404))
        if response.status_code == 200:
            return response.json()["object"]["sha"]
        # A bad token or repo name is also a 404: do not mistake that for "no photos"
        self._request("GET", "")
        return None

    def _read(self, path: str, ref: str) -> bytes:
        return self._request("GET", f"/contents/{path}", raw=True, params={"ref": ref}).content

    # -- Reading ------------------------------------------------------------

    def load(self) -> dict:
        """Return the index: ``{"entries": [...], "comment": {...} | None}``."""
        head = self._head()
        return self._load_at(head) if head else _empty_index()

    def _load_at(self, commit: str) -> dict:
        try:
            return json.loads(self._read("index.json", commit))
        except ValueError as e:
            raise PhotoStoreError("index.json is not valid JSON") from e

    def photo(self, entry_id: str) -> bytes:
        return self._read(f"photos/{entry_id}.jpg", self.branch)

    def thumb(self, entry_id: str) -> bytes:
        return self._read(f"thumbs/{entry_id}.jpg", self.branch)

    # -- Writing ------------------------------------------------------------

    def add(self, entry: dict, photo: bytes, thumb: bytes, comment: Optional[dict]) -> dict:
        """Publish an entry. ``comment`` becomes the page comment when given."""
        def change(index: dict) -> dict:
            index["entries"].append(entry)
            index["comment"] = comment
            return index

        return self._commit(
            change,
            {f"photos/{entry['id']}.jpg": photo, f"thumbs/{entry['id']}.jpg": thumb},
            f"Add photo {entry['id']}",
        )

    def delete(self, entry_id: str) -> dict:
        """Remove an entry. The picture stays in the branch's git history."""
        def change(index: dict) -> dict:
            index["entries"] = [e for e in index["entries"] if e["id"] != entry_id]
            # The comment may describe the removed photo
            index["comment"] = None
            return index

        return self._commit(
            change,
            {f"photos/{entry_id}.jpg": None, f"thumbs/{entry_id}.jpg": None},
            f"Delete photo {entry_id}",
        )

    def _blob(self, content: bytes) -> str:
        body = {"content": base64.b64encode(content).decode(), "encoding": "base64"}
        return self._request("POST", "/git/blobs", json=body).json()["sha"]

    def _commit(
        self,
        change: Callable[[dict], dict],
        files: Dict[str, Optional[bytes]],
        message: str,
    ) -> dict:
        """Apply ``change`` to the index and write/delete ``files`` in one commit."""
        def item(path: str, sha: Optional[str]) -> dict:
            return {"path": path, "mode": "100644", "type": "blob", "sha": sha}

        file_items = [
            item(path, None if content is None else self._blob(content))
            for path, content in files.items()
        ]

        for attempt in range(_ATTEMPTS):
            head = self._head()
            index = change(self._load_at(head) if head else _empty_index())
            content = json.dumps(index, ensure_ascii=False, indent=1).encode()

            tree = {"tree": file_items + [item("index.json", self._blob(content))]}
            commit = {"message": message, "parents": []}
            if head:
                parent = self._request("GET", f"/git/commits/{head}").json()
                tree["base_tree"] = parent["tree"]["sha"]
                commit["parents"] = [head]
            commit["tree"] = self._request("POST", "/git/trees", json=tree).json()["sha"]
            new = self._request("POST", "/git/commits", json=commit).json()["sha"]

            # Not forced, so GitHub refuses (409/422) if the branch has moved on
            if head:
                response = self._request(
                    "PATCH", f"/git/refs/heads/{self.branch}", ok=(200, 409, 422),
                    json={"sha": new, "force": False},
                )
            else:
                response = self._request(
                    "POST", "/git/refs", ok=(201, 409, 422),
                    json={"ref": f"refs/heads/{self.branch}", "sha": new},
                )
            if response.status_code in (200, 201):
                return index
            time.sleep(0.3 * (attempt + 1))
        raise PhotoStoreError("The photo branch is busy or protected. Please try again.")
