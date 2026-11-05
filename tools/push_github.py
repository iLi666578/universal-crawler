"""把当前工作区通过 GitHub REST API 推上去。

为什么不用 `git push`：这台机器上 `github.com` 被代理拦掉了
（`CONNECT tunnel failed, response 502`），只放行了 `api.github.com`。
所以走 API 建 blob → tree → commit → ref，效果和 push 一样。

    set GITHUB_TOKEN=ghp_xxx
    python tools/push_github.py [owner/repo]

Token 权限：仓库已存在时只需 Contents: Read and write；
仓库要现建，还需要 Administration: Read and write（经典 token 用 repo 作用域）。
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
DEFAULT_REPO = "iLi666578/-"
BRANCH = "main"
MESSAGE = "初始化：翔的爬虫（通用网页采集工具）"


def token() -> str:
    value = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    value = value.strip()
    if not value:
        raise SystemExit("没有找到 GITHUB_TOKEN 环境变量")
    return value


def api(method: str, path: str, payload: dict | None = None, ok: tuple = (200, 201, 204)):
    url = path if path.startswith("http") else API + path
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token()}")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    request.add_header("User-Agent", "crawl-push")

    try:
        with urllib.request.urlopen(request, timeout=60) as resp:
            body = resp.read()
            return resp.status, (json.loads(body) if body else None)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(body)
        except Exception:
            detail = {"raw": body[:400]}
        return exc.code, detail


def tracked_files() -> list[tuple[str, bytes]]:
    """按 git 的视角取文件，天然排除 .gitignore 里的东西。"""
    out = subprocess.run(
        ["git", "ls-files", "-z"], capture_output=True, check=True
    ).stdout
    paths = [p for p in out.decode("utf-8").split("\0") if p]
    files = []
    for path in paths:
        with open(path, "rb") as fh:
            files.append((path, fh.read()))
    return files


def ensure_repo(owner: str, name: str) -> dict:
    status, info = api("GET", f"/repos/{owner}/{urllib.parse.quote(name)}")
    if status == 200:
        print(f"仓库已存在：{info['full_name']}（private={info['private']}）")
        return info
    if status != 404:
        raise SystemExit(f"查询仓库失败 {status}: {info}")

    print("仓库不存在，尝试创建…")
    status, info = api(
        "POST",
        "/user/repos",
        {
            "name": name,
            "private": True,
            "description": "翔的爬虫 · 通用网页采集台",
            "auto_init": False,
        },
    )
    if status not in (200, 201):
        raise SystemExit(
            f"创建仓库失败 {status}: {info}\n"
            "如果你已经在网页上建好了同名私有仓库，说明 token 缺少 Contents 权限；"
            "否则需要 Administration: Read and write 才能代建。"
        )
    print(f"已创建：{info['full_name']}")
    return info


def head_sha(owner: str, name: str) -> tuple[str | None, str | None]:
    """返回 (commit sha, tree sha)。空仓库返回 (None, None)。"""
    status, info = api("GET", f"/repos/{owner}/{name}/git/ref/heads/{BRANCH}")
    if status != 200:
        return None, None
    sha = info["object"]["sha"]
    status, commit = api("GET", f"/repos/{owner}/{name}/git/commits/{sha}")
    if status != 200:
        return sha, None
    return sha, commit["tree"]["sha"]


def main() -> int:
    repo = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_REPO
    if "/" not in repo:
        raise SystemExit("用法：python tools/push_github.py owner/repo")
    owner, name = repo.split("/", 1)

    info = ensure_repo(owner, name)
    files = tracked_files()
    total = sum(len(b) for _, b in files)
    print(f"待上传 {len(files)} 个文件，共 {total / 1024:.0f} KB")

    tree = []
    for index, (path, blob) in enumerate(files, 1):
        status, res = api(
            "POST",
            f"/repos/{owner}/{name}/git/blobs",
            {"content": base64.b64encode(blob).decode(), "encoding": "base64"},
        )
        if status not in (200, 201):
            raise SystemExit(f"上传 {path} 失败 {status}: {res}")
        tree.append({"path": path, "mode": "100755" if path.endswith(".sh") else "100644",
                     "type": "blob", "sha": res["sha"]})
        print(f"  [{index}/{len(files)}] {path}")

    parent, base_tree = head_sha(owner, name)
    payload: dict = {"tree": tree}
    if base_tree:
        # 已有内容时保留仓库里别的文件，只覆盖本次上传的这些
        payload["base_tree"] = base_tree

    status, res = api("POST", f"/repos/{owner}/{name}/git/trees", payload)
    if status not in (200, 201):
        raise SystemExit(f"创建目录树失败 {status}: {res}")
    root = res["sha"]

    commit_payload = {"message": MESSAGE, "tree": root}
    if parent:
        commit_payload["parents"] = [parent]
    status, res = api("POST", f"/repos/{owner}/{name}/git/commits", commit_payload)
    if status not in (200, 201):
        raise SystemExit(f"创建提交失败 {status}: {res}")
    commit = res["sha"]

    if parent:
        status, res = api(
            "PATCH", f"/repos/{owner}/{name}/git/refs/heads/{BRANCH}", {"sha": commit, "force": False}
        )
        action = "更新"
    else:
        status, res = api(
            "POST", f"/repos/{owner}/{name}/git/refs",
            {"ref": f"refs/heads/{BRANCH}", "sha": commit},
        )
        action = "创建"
    if status not in (200, 201):
        raise SystemExit(f"{action}分支失败 {status}: {res}")

    if not parent and not info.get("default_branch"):
        api("PATCH", f"/repos/{owner}/{name}", {"default_branch": BRANCH})

    print()
    print(f"完成：{action} {BRANCH} → {commit[:7]}")
    print(f"地址：https://github.com/{owner}/{name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
