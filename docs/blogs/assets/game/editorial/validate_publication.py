#!/usr/bin/env python3
"""复核本地文章交付；只读正文和图片，不启动游戏、不访问线上账号。"""
from pathlib import Path
import argparse
import hashlib
import json
import re
import struct
import subprocess
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
BLOGS = HERE.parents[2]
ROOT = BLOGS.parents[1]


def read_json(path):
    """读取 UTF-8 制作记录。"""
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    """计算文件完整内容的 SHA-256。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prose_count(text):
    """正文汉字：排除标题、代码、图片、链接地址和文末相关内容。"""
    text = text.split("### 相关内容", 1)[0]
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"```[^\n]*\n.*?```", "", text, flags=re.S)
    text = re.sub(r"`[^`]*`", "", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\{\{IMG:[^}]+\}\}", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^#{1,6} .*?$", "", text, flags=re.M)
    text = re.sub(r"^> 本文回顾.*?$", "", text, flags=re.M)
    return len(re.findall(r"[\u4e00-\u9fff]", text))


def validate(require_ready=False):
    """逐篇检查结构、资源、原稿代码保留与新增片段出处，并输出可定位的错误。"""
    baseline = read_json(HERE / "baseline.json")
    changes = {x["id"]: x for x in read_json(HERE / "revision-2026-12-10.json")}
    sources = {x["id"]: x for x in read_json(HERE / "code_sources.json")}
    links = {x["id"]: x for x in read_json(HERE / "series_links.json")}
    diagrams = {x["path"]: x for x in read_json(HERE / "diagram_render_results.json")}
    ledger = {x["id"]: x for x in read_json(HERE / "publication_ledger.json")["articles"]}
    directory = (BLOGS / "发布准备清单.md").read_text(encoding="utf-8")
    errors, rows, all_images = [], [], set()
    code_counts = {}

    def check(ok, message):
        if not ok:
            errors.append(message)

    check(len(baseline["articles"]) == 80, "基线必须有 80 篇")
    check(len(list(BLOGS.glob("[0-9][0-9]-*.publish.json"))) == 80, "配置必须有 80 份")
    for a in baseline["articles"]:
        ident = a["id"]
        p = BLOGS / a["file"]
        t = p.read_text(encoding="utf-8")
        audited_text = t
        audit_path = HERE / "publication-link-audit.json"
        if audit_path.exists():
            for audit in reversed(read_json(audit_path)["changes"]):
                if audit["id"] != ident:
                    continue
                check(hashlib.sha256(audited_text.encode()).hexdigest() == audit["afterSha256"], ident + " 内链审计结果哈希")
                for rep in audit["replacements"]:
                    target = ledger[rep["targetId"]]
                    check(target.get("publishedUrl") and rep["to"] == "[" + rep["from"] + "](" + target["publishedUrl"] + ")", ident + " 内链真实台账匹配")
                    check(rep["to"] in audited_text, ident + " 内链审计替换缺失")
                    audited_text = audited_text.replace(rep["to"], rep["from"])
                check(hashlib.sha256(audited_text.encode()).hexdigest() == audit["beforeSha256"], ident + " 内链审计原文哈希")
        config = read_json(p.with_suffix(".publish.json"))
        check(ledger[ident]["title"] == config["title"] and ledger[ident]["file"] == a["file"], ident + " 发布台账")
        check(f"[{config['title']}](./{a['file']})" in directory, ident + " 当前目录标题")
        actual_refs = re.findall(r"第\d{2}篇《[^》]+》", t)
        check(actual_refs == [r["replacement"] for r in links[ident]["references"]], ident + " 前文映射数量/顺序")
        for ref in links[ident]["references"]:
            target_title = changes[ref["target"]]["title"]
            check(ref["replacement"] == "第" + ref["target"][-2:] + "篇《" + target_title + "》", ident + " 回顾标题不同步")
        check(changes[ident]["reading"]["url"] in t, ident + " 推荐记录不同步")
        check(config["id"] == ident and config["title"] == changes[ident]["title"] == t.splitlines()[0][2:], ident + " 标题/ID")
        check(config["schemaVersion"] == 2 and config["platform"] == "csdn", ident + " 配置版本")
        check(config["categoryNames"] == ["末法纪元", "Godot"] and "categoryName" not in config, ident + " 双分类")
        check(config["articleType"] == "original", ident + " 原创类型")
        check(0 < len(config["description"]) <= 250 and len(config["tags"]) == 5, ident + " 简介/标签")
        check(isinstance(config["ready"], bool) and (config["ready"] or not require_ready), ident + " 本地就绪状态")
        check(not re.search(r"PUBLISH_ASSIST|\{\{(?:IMG|LINK):", t), ident + " 发布占位残留")
        check(t.count("```") % 2 == 0, ident + " 代码围栏不成对")
        blocks = re.findall(r"```([^\n]*)\n(.*?)```", t, re.S)
        old_blocks = re.findall(r"```([^\n]*)\n(.*?)```", a["body"], re.S)
        cursor = 0
        for block in old_blocks:
            while cursor < len(blocks) and blocks[cursor] != block:
                cursor += 1
            check(cursor < len(blocks), ident + " 原稿代码缺失或被改写")
            cursor += 1
        check(len(blocks) == len(sources[ident]["blocks"]), ident + " 代码出处数量")
        for (language, code), rec in zip(blocks, sources[ident]["blocks"]):
            check(hashlib.sha256(code.encode()).hexdigest() == rec["sha256"], ident + " 代码出处哈希")
            if rec["kind"] == "source_excerpt":
                check(not rec["unmatchedLines"], ident + " 代码与源码有未匹配语句")
                check(rec["url"] in t and rec["commit"] in rec["url"], ident + " 固定源码链接")
                raw = subprocess.check_output(["git", "show", rec["commit"] + ":" + rec["path"]], cwd=ROOT, text=True)
                region = "\n".join(raw.splitlines()[rec["startLine"]-1:rec["endLine"]])
                normalize = lambda line: re.sub(r"\s+", "", line.split("#")[0]).replace("\\", "")
                flat = "".join(normalize(line) for line in region.splitlines())
                offset = 0
                for line in code.splitlines():
                    value = normalize(line)
                    if not value:
                        continue
                    at = flat.find(value, offset)
                    check(at >= 0, ident + " 源码行号范围不含片段: " + rec["path"])
                    if at >= 0:
                        offset = at + len(value)
        check("各位看官" not in t and "大家好，我是" not in t, ident + " 固定开场残留")
        check("点赞、收藏并关注" in t, ident + " 互动结尾")
        check(t.rstrip().endswith("> **本文由 FungLeo 主导，Deepseek 优化校阅，归档在 https://fungleo.com ，转发请注明首发地址，谢谢大家！**"), ident + " 新版署名")
        check("blog.csdn.net/fungleo/article/details/" in t.split("### 相关内容", 1)[1], ident + " 已发布延伸阅读")
        check(config["title"].startswith("Godot 游戏开发·末法纪元 " + a["number"] + "·"), ident + " 新版标题格式")
        for index, (language, code) in enumerate(blocks):
            code_counts[language] = code_counts.get(language, 0) + 1
            if language == "sh":
                result = subprocess.run(["sh", "-n"], input=code, text=True, capture_output=True)
                check(result.returncode == 0, f"{ident} shell 段 {index}: {result.stderr}")
            elif language == "python":
                try:
                    compile(code, f"{ident}-block-{index}", "exec")
                except SyntaxError as e:
                    check(False, f"{ident} Python 段 {index}: {e}")
            elif language == "json":
                try:
                    json.loads(code)
                except json.JSONDecodeError as e:
                    check(False, f"{ident} JSON 段 {index}: {e}")
        paths = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", t)
        check(len(paths) == 3 and len(set(paths)) == 3, ident + " 必须有三张不同配图")
        check(config["cover"] in paths, ident + " 封面未引用")
        image_rows = []
        for relative in paths:
            image_path = BLOGS / relative
            check(relative.startswith("./assets/game/" + ident + "/"), ident + " 图片路径越界")
            check(image_path.is_file(), ident + " 缺少图片 " + relative)
            if not image_path.is_file():
                continue
            data = image_path.read_bytes()
            check(data[:8] == b"\x89PNG\r\n\x1a\n", ident + " 非 PNG")
            width, height = struct.unpack(">II", data[16:24])
            is_cover = image_path.name == "封面.png"
            ratio = 16 / 9 if is_cover else 3 / 2
            check(abs(width / height - ratio) < 0.01, ident + " 图片比例 " + relative)
            check(width >= 1400, ident + " 图片清晰度 " + relative)
            sha = digest(image_path)
            key = relative.removeprefix("./")
            if not is_cover:
                check(key in diagrams and diagrams[key]["sha256"] == sha, ident + " 图解制作记录校验")
            all_images.add(key)
            image_rows.append({"path": key, "width": width, "height": height, "sha256": sha})
        check(hashlib.sha256(audited_text.encode()).hexdigest() == changes[ident]["afterSha256"], ident + " 正文变更记录哈希")
        source = subprocess.check_output(["git", "show", f"6c7aa51b:docs/blogs/{a['file']}"], cwd=ROOT)
        check(hashlib.sha256(source).hexdigest() == a["sha256"], ident + " 历史审阅基线不一致")
        for ref in links[ident]["references"]:
            check(int(ref["target"][-2:]) < int(a["number"]), ident + " 引用了后文")
            check(ref["replacement"] in t, ident + " 系列引用记录不一致")
        before, after = prose_count(a["body"]), prose_count(t)
        check(2200 <= after <= 3000, ident + f" 正文篇幅 {after}")
        rows.append({"id": ident, "file": a["file"], "beforeChineseCharacters": before,
                     "afterChineseCharacters": after, "images": image_rows,
                     "codeBlocks": len(blocks), "seriesReferences": len(links[ident]["references"]),
                     "ready": config["ready"], "sha256": digest(p)})
    check(len(all_images) == 240, "必须引用 240 张不同图片")
    check(len(list((BLOGS / "assets/game").glob("GAME-*/*.png"))) == 240, "配图目录必须有 240 张 PNG")
    diff = subprocess.run(["git", "diff", "--check"], cwd=ROOT, text=True, capture_output=True)
    check(diff.returncode == 0, "git diff --check: " + diff.stdout + diff.stderr)
    changed = subprocess.check_output(["git", "diff", "--name-only", "-z"], cwd=ROOT, text=True).strip("\0").split("\0")
    check(all(p.startswith("docs/blogs/") for p in changed if p), "存在博客目录外的已跟踪修改")
    return {"date": datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(), "executedAt": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), "historicalAuditDate": "2026-11-05", "passed": not errors, "errors": errors,
            "scope": "本地文章/发布配置/配图静态检查；不代表线上发布或游戏测试通过",
            "sourceAuditCommit": "6c7aa51b", "sourceHead": baseline["commit"],
            "articleCount": len(rows), "imageCount": len(all_images), "codeBlocks": code_counts,
            "seriesReferences": sum(r["seriesReferences"] for r in rows), "articles": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-ready", action="store_true", help="同时要求配置 ready=true")
    parser.add_argument("--output", type=Path, help="把检查结果写入指定 JSON；省略则只打印摘要")
    args = parser.parse_args()
    report = validate(args.require_ready)
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "articles"}, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["passed"] else 1)
