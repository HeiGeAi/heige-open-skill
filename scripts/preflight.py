#!/usr/bin/env python3
"""HeiGeAi 开源发布前硬检查。

用法:
    python3 preflight.py <repo-path> [--check-links] [--git-range <base>..<head>]

检查项:
    1. 必备文件: README.md / LICENSE (缺 .gitignore 只给 WARN)
    2. LICENSE 类型识别; PolyForm 必须带 Required Notice
    3. git 历史: 邮箱只允许 noreply, commit 信息禁 Co-Authored-By;
       默认检查全历史, --git-range 只检查指定提交范围
    4. SKILL.md frontmatter: 顶层键白名单, name 与目录名一致
    5. 源码和文档检查凭证、邮箱、当前用户路径与可选私有词表，另列文档域名与句柄
    6. --check-links: README 外链存活检查

退出码: 有 ERROR 时为 1, 否则 0。WARN 逐条人工判断。
"""

import argparse
import codecs
import io
import ipaddress
import os
import re
import subprocess
import sys
import urllib.request
from urllib.parse import urlsplit
from pathlib import Path

ALLOWED_EMAIL_SUFFIX = "@users.noreply.github.com"
ALLOWED_SERVICE_EMAILS = {"noreply@github.com"}
ALLOWED_FRONTMATTER_KEYS = {"name", "description", "allowed-tools",
                            "compatibility", "license", "metadata"}
# 无需人工核查的域名: 基础设施、保留 TLD、官方站点
DOMAIN_ALLOWLIST_SUFFIXES = (
    "github.com", "githubusercontent.com", "github.io", "shields.io",
    "example.com", ".example", ".invalid", ".test", "localhost",
    "anthropic.com", "claude.ai", "claude.com", "openai.com",
    "polyformproject.org", "opensource.org", "python.org", "nodejs.org",
)

errors, warns, infos = [], [], []


def rel(path, root):
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def text_codec(sample):
    """Recognize BOM-marked Windows text before treating NUL bytes as binary."""
    # The UTF-32 little-endian mark starts with the UTF-16 little-endian mark.
    if sample.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return "utf-32"
    if sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    if sample.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    return None if b"\0" in sample else "utf-8"


def document_text(path):
    with path.open("rb") as stream:
        encoding = text_codec(stream.read(8192)) or "utf-8"
        stream.seek(0)
        return io.TextIOWrapper(stream, encoding=encoding, errors="replace").read()


def check_required_files(root):
    if not (root / "README.md").exists():
        errors.append("缺 README.md")
    if not (root / "LICENSE").exists():
        errors.append("缺 LICENSE")
    if not (root / ".gitignore").exists():
        warns.append("缺 .gitignore, 确认是否需要")


def check_license(root):
    lic = root / "LICENSE"
    if not lic.exists():
        return
    text = document_text(lic)
    spdx = re.search(r"^SPDX-License-Identifier:\s*([^\r\n]+)", text, re.M)
    identifier = spdx.group(1).strip() if spdx else ""
    if identifier == "LicenseRef-MITNC-1.0":
        infos.append("协议: LicenseRef-MITNC-1.0 (MIT + NO CLAUDE)")
        if "MIT + NO CLAUDE" not in text or "Excluded Party" not in text:
            errors.append("MITNC 标识与协议正文不一致，请核对 LICENSE")
    elif identifier and identifier not in {"MIT", "PolyForm-Noncommercial-1.0.0"}:
        warns.append("自定义或未识别的 SPDX 标识，人工确认协议选型")
    elif "PolyForm Noncommercial" in text:
        infos.append("协议: PolyForm Noncommercial 1.0.0")
        if not re.search(r"^Required Notice: Copyright .*HeiGeAi", text, re.M):
            errors.append("PolyForm LICENSE 缺开头的 Required Notice 行"
                          "(Required Notice: Copyright <年> HeiGeAi (Blake Xu) (https://github.com/HeiGeAi))")
    elif identifier == "MIT" or (not identifier and
            re.match(r"^(?:The )?MIT License\s*$", text.lstrip("\ufeff \r\n"), re.M)):
        infos.append("协议: MIT")
        if "HeiGeAi" not in text:
            warns.append("MIT LICENSE 的 Copyright 行没写 HeiGeAi (Blake Xu)")
    else:
        warns.append("LICENSE 类型识别不出来, 人工确认协议选型")


def check_git_history(root, git_range=None):
    if not (root / ".git").exists():
        infos.append("还没 git init, 跳过历史检查(建仓后记得复跑)")
        return
    revision_args = []
    scope = "提交历史"
    if git_range:
        parts = git_range.split("..")
        if len(parts) != 2 or not all(parts) \
                or any(part.startswith(("-", ".")) or re.search(r"\s", part) for part in parts):
            errors.append(f"git 提交范围格式无效: {git_range} (必须是 <base>..<head>)")
            return
        revision_args = [git_range]
        scope = f"提交范围 {git_range}"
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "log", "--format=%an%x00%ae%x00%cn%x00%ce", *revision_args, "--"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        bodies = subprocess.run(
            ["git", "-C", str(root), "log", "--format=%B", *revision_args, "--"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except FileNotFoundError:
        warns.append("环境里没有 git 命令, 跳过历史检查, 装好 git 后必须复跑")
        return
    except subprocess.CalledProcessError as exc:
        if git_range:
            detail = (exc.stderr or exc.stdout or "git log 失败").strip()
            errors.append(f"git 提交范围无法检查: {git_range} ({detail})")
            return
        detail = (exc.stderr or "").strip()
        if "does not have any commits yet" in detail:
            infos.append("git 历史为空, 跳过历史检查")
            return
        # 其余 git 失败一律 fail-closed: 身份闸门未执行不能当成通过
        errors.append(f"git 历史检查失败({detail or 'git log 异常'}), "
                      "提交身份未核查, 修好 git 环境后复跑")
        return
    idents = sorted(set(line for line in out.splitlines() if line.strip()))
    for ident in idents:
        fields = ident.split("\x00")
        if len(fields) != 4:
            errors.append(f"{scope}身份字段解析异常")
            continue
        # author 与 committer 身份同等对待, 两者都会进入公开 git 历史
        for role, email in (("author", fields[1]), ("committer", fields[3])):
            if not public_git_email(email):
                errors.append(f"{scope}的 {role} 有非 noreply 邮箱，请核对提交身份")
    if re.search(r"co-authored-by", bodies, re.I):
        errors.append(f"{scope}的 commit 信息里有 Co-Authored-By 标记, 公开仓库不允许")
    if git_range:
        infos.append(f"已检查 git 提交范围: {git_range}")


def parse_frontmatter_keys(text):
    text = text.lstrip("\ufeff")  # 容忍 UTF-8 BOM
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    if not m:
        return None, None
    keys, name_val = [], None
    for line in m.group(1).splitlines():
        km = re.match(r"^([A-Za-z][\w-]*):", line)  # 顶层键: 行首无缩进
        if km:
            keys.append(km.group(1))
            if km.group(1) == "name":
                name_val = line.split(":", 1)[1].strip().strip("\"'")
    return keys, name_val


def check_skill_frontmatter(root):
    skill_md = root / "SKILL.md"
    if not skill_md.exists():
        return
    text = document_text(skill_md)
    keys, name_val = parse_frontmatter_keys(text)
    if keys is None:
        errors.append("SKILL.md 缺 frontmatter")
        return
    bad = [k for k in keys if k not in ALLOWED_FRONTMATTER_KEYS]
    if bad:
        errors.append(f"SKILL.md frontmatter 顶层键越界: {bad} "
                      f"(只允许 {sorted(ALLOWED_FRONTMATTER_KEYS)}, 其余放 metadata: 下)")
    if not name_val:
        errors.append("SKILL.md frontmatter 缺 name")
    elif name_val != root.resolve().name:
        errors.append(f"skill 三一致破坏: frontmatter name={name_val} 目录名={root.resolve().name}")


# 实体扫描只认这些真实 TLD, 避免把代码里的 args.action 之类误报成域名
REAL_TLDS = {"com", "net", "org", "io", "ai", "cn", "dev", "app", "me", "co",
             "cc", "xyz", "space", "site", "top", "info", "mom", "run", "sh",
             "cloud", "tech", "online", "store", "vip", "fun", "im", "tv",
             "example", "invalid", "test"}


# 发布范围由 Git 定义，包含受版本控制的生成物和未忽略的新文件。
def public_files(root):
    if (root / ".git").exists():
        try:
            paths = subprocess.run(
                ["git", "-C", str(root), "ls-files", "--cached", "--others",
                 "--exclude-standard", "-z"], capture_output=True, check=True,
            ).stdout
        except (OSError, subprocess.CalledProcessError):
            errors.append("无法读取待发布文件列表，请核对 Git 工作区")
            return
        for item in paths.split(b"\0"):
            if item:
                yield root / os.fsdecode(item)
    else:
        def failed(_):
            errors.append("无法完整遍历待发布目录")
        for parent, dirs, files in os.walk(root, onerror=failed):
            dirs[:] = sorted(set(dirs) - {".git", "node_modules", ".venv", "__pycache__"})
            for name in sorted(files):
                yield Path(parent) / name


EMAIL = re.compile(
    r"(?<![a-z0-9_.+-])([a-z0-9_.+-]+@(?:[a-z0-9-]+\.)+[a-z]{2,})(?![a-z0-9_-])", re.I | re.ASCII)
CREDENTIAL = re.compile(
    r"(?<![a-zA-Z0-9_-])(?:(?:sk-|gh[pousr]_|github_pat_|sk_live_|xox[baprs]-|AKIA)"
    r"[a-zA-Z0-9_-]{17,}|-----BEGIN (?:OPENSSH |EC |RSA |DSA |ENCRYPTED )?PRIVATE KEY-----)")
RESERVED = ("example.com", "example.net", "example.org", "example", "invalid", "test")


def public_git_email(email):
    lowered = email.lower()
    return lowered in ALLOWED_SERVICE_EMAILS or (
        lowered.endswith(ALLOWED_EMAIL_SUFFIX) and lowered.count("@") == 1
        and bool(lowered.split("@")[0]))


def private_email(match):
    address = match.group(1).lower()
    domain = address.split("@")[1]
    if public_git_email(address) or any(domain == d or domain.endswith("." + d) for d in RESERVED):
        return False
    if address.startswith("git@") and domain == "github.com" and match.string[match.end():].startswith(":"):
        return False
    return not re.search(r"@\d+x\.(png|svg|webp|jpg|jpeg|gif|ico)$", address)


def load_terms(root, filename):
    if not filename:
        return ()
    try:
        path = Path(filename).expanduser().resolve(strict=True)
        if root.resolve() in path.parents or path == root.resolve():
            errors.append("私有词表必须放在发布目录外")
            return ()
        terms = tuple(line.strip().casefold()
                      for line in path.read_text(encoding="utf-8-sig").splitlines()
                      if line.strip() and not line.lstrip().startswith("#"))
    except (OSError, UnicodeError, RuntimeError):
        errors.append("无法读取指定私有词表")
        return ()
    if not terms:
        errors.append("指定私有词表为空")
    return terms


def check_public_text(root, filename=None, contacts=()):
    approved = set()
    for entry in contacts:
        path, delimiter, address = entry.rpartition("=")
        if not path or not delimiter or not EMAIL.fullmatch(address):
            errors.append("公开联系地址格式应为相对路径=完整邮箱")
            continue
        approved.add((Path(path).as_posix(), address.casefold()))
    terms = load_terms(root, filename)
    user = Path.home().name
    home = re.compile(r"(?:/Users/|/home/|[A-Z]:[\\/]Users[\\/])" +
                      re.escape(user) + r"(?![\w.-])", re.I)
    docs = []
    count = 0
    for path in public_files(root):
        relative = rel(path, root)
        if path.is_symlink() or any((root / p).is_symlink() for p in path.relative_to(root).parents):
            errors.append(f"{relative} 是符号链接，请单独核对发布内容")
            continue
        if not path.exists():
            continue  # tracked file removed in the working tree
        if not path.is_file():
            warns.append(f"{relative} 非普通文件，请核对是否为子模块")
            continue
        try:
            with path.open("rb") as stream:
                encoding = text_codec(stream.read(8192))
                if encoding is None:
                    continue
                stream.seek(0)
                count += 1
                clean = True
                # A malformed declared Unicode encoding must never count as a clean scan.
                text = io.TextIOWrapper(stream, encoding=encoding,
                                        errors="replace" if encoding == "utf-8" else "strict")
                for lineno, line in enumerate(text, 1):
                    categories = []
                    if CREDENTIAL.search(line):
                        categories.append("疑似凭证")
                    if "@" in line and any(
                            private_email(m) and (relative, m.group().casefold()) not in approved
                            for m in EMAIL.finditer(line)):
                        categories.append("非示例邮箱")
                    if user and ("/" in line or "\\" in line) and home.search(line):
                        categories.append("本机用户路径")
                    folded = line.casefold() if terms else ""
                    if any(term in folded for term in terms):
                        categories.append("私有词表命中")
                    if categories:
                        errors.append(f"{relative}:{lineno} {'、'.join(categories)}")
                        clean = False
                if clean and path.suffix.lower() in {".md", ".txt", ".html"}:
                    docs.append(path)
        except (OSError, UnicodeError):
            errors.append(f"{relative} 无法读取或编码错误")
    infos.append(f"检查 {count} 份文本，私有词表" + ("已启用" if terms else "未配置"))
    return docs


def domain_allowed(domain):
    d = domain.lower()
    return any(d == s or d.endswith("." + s.lstrip("."))
               for s in DOMAIN_ALLOWLIST_SUFFIXES)


def check_entities(root, docs):
    domains, handles = {}, {}
    dom_re = re.compile(r"\b((?:[a-z0-9-]+\.)+([a-z]{2,}))(?!\()\b", re.I)
    handle_re = re.compile(r"github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))\b")
    for p in docs:
        text = document_text(p)
        for m in dom_re.finditer(text):
            dom, tld = m.group(1), m.group(2).lower()
            if tld in REAL_TLDS and not domain_allowed(dom) and not re.match(r"^[\d.]+$", dom):
                domains.setdefault(dom, rel(p, root))
        for m in handle_re.finditer(text):
            h = m.group(1)
            if h.lower() not in {"heigeai", "blakexu", "polyformproject", "anthropics"}:
                handles.setdefault(h, rel(p, root))
    if domains:
        items = sorted(domains.items())
        listing = ", ".join(f"{d}({loc})" for d, loc in items[:20])
        if len(items) > 20:
            listing += f", ... 另省略 {len(items) - 20} 条, 请在仓库内 grep 全量核查"
        infos.append(f"需人工核查的域名清单(RDAP 逐一查注册): {listing}")
    if handles:
        items = sorted(handles.items())
        listing = ", ".join(f"{h}({loc})" for h, loc in items[:20])
        if len(items) > 20:
            listing += f", ... 另省略 {len(items) - 20} 条, 请在仓库内 grep 全量核查"
        infos.append(f"需人工核查的 GitHub 句柄(gh api users/<句柄> 查存在): {listing}")


def extract_readme_urls(text):
    raw = re.findall(
        r"https?://[^\s)\"'<>\]`\u2000-\u206f\u3000-\u303f\uff00-\uffef\u4e00-\u9fff]+",
        text,
    )
    cleaned = {u.rstrip(".,;:") for u in raw}
    return sorted(u for u in cleaned if "img.shields.io" not in u)


def is_doc_link(url):
    # Local examples, API endpoints and literal addresses are not public
    # documentation. Do not contact them during an optional README check.
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        if (parts.scheme not in {"http", "https"} or parts.username is not None
                or parts.password is not None or parts.port not in {None, 80, 443}
                or "." not in host or host.startswith("api.")
                or host.endswith((".local", ".localhost", ".internal", ".lan"))
                or any(host == x or host.endswith("." + x) for x in RESERVED)):
            return False
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return bool(re.fullmatch(r"[a-z0-9.-]+[.][a-z]{2,}", host))
        return False
    except ValueError:
        return False


class DocumentRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_doc_link(newurl):
            raise ValueError("非公共文档跳转")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_links(root):
    readme = root / "README.md"
    if not readme.exists():
        return
    urls = extract_readme_urls(document_text(readme))
    opener = urllib.request.build_opener(DocumentRedirect)
    checked = 0
    for index, url in enumerate(urls, 1):
        if not is_doc_link(url):
            continue
        checked += 1
        label = f"README 链接 #{index} ({urlsplit(url).hostname})"
        try:
            req = urllib.request.Request(url, method="GET",
                                         headers={"User-Agent": "Mozilla/5.0 (preflight-check)"})
            with opener.open(req, timeout=10) as resp:
                if resp.status >= 400:
                    warns.append(f"外链异常 {resp.status}: {label}")
        except Exception as exc:
            warns.append(f"外链打不开: {label} ({getattr(exc, 'code', type(exc).__name__)})")
    infos.append(f"外链检查完成，共 {checked} 条。另跳过 {len(urls) - checked} 条非文档或示例链接。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo_path")
    parser.add_argument("--check-links", action="store_true")
    parser.add_argument("--git-range", metavar="BASE..HEAD")
    parser.add_argument("--denylist", default=os.environ.get("HEIGE_PREFLIGHT_DENYLIST"),
                        help="仓库外的 UTF-8 私有词表，每行一条，# 开头为注释")
    parser.add_argument("--public-contact", action="append", default=[], metavar="FILE=EMAIL",
                        help="指定单个文件中已人工核实的公开联系地址，可重复指定")
    args = parser.parse_args()
    root = Path(args.repo_path).expanduser().resolve()
    if not root.is_dir():
        print(f"目录不存在: {root}")
        sys.exit(2)

    check_required_files(root)
    if not (root / "LICENSE").is_symlink():
        check_license(root)
    check_git_history(root, args.git_range)
    if not (root / "SKILL.md").is_symlink():
        check_skill_frontmatter(root)
    docs = check_public_text(root, args.denylist, args.public_contact)
    check_entities(root, docs)
    if args.check_links and not errors:
        check_links(root)

    print(f"\n=== preflight: {root.resolve().name} ===")
    for msg in errors:
        print(f"[ERROR] {msg}")
    for msg in warns:
        print(f"[WARN]  {msg}")
    for msg in infos:
        print(f"[INFO]  {msg}")
    print(f"\n结果: {len(errors)} ERROR / {len(warns)} WARN / {len(infos)} INFO")
    if errors:
        print("ERROR 清零才能 push。")
        sys.exit(1)
    print("硬检查通过。WARN 逐条人工判断, 再过 references/checklist.md 五项人工清单。")


if __name__ == "__main__":
    main()
