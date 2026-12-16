"""Build a reproducible skill bundle from an explicit list, never from a data folder."""
import argparse
from pathlib import Path
import hashlib
import zipfile

SKILL = "literature-download"
ALLOW = (
    "SKILL.md", "agents/openai.yaml", "examples/queue.csv", "requirements.txt",
    "requirements-browser.txt", "scripts/browser_fetch.py", "scripts/literature.py",
    "scripts/oa.py", "scripts/zotero_export.py", "scripts/启动下载专用浏览器.cmd",
)


def build(directory):
    base = Path(__file__).resolve().parents[1] / SKILL
    directory = Path(directory).resolve()
    if directory.is_relative_to(base):
        raise ValueError("请在技能目录之外打包")
    directory.mkdir(parents=True, exist_ok=True)
    pack = directory / (SKILL + ".zip")
    with zipfile.ZipFile(pack, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for rel in ALLOW:
            path = base / rel
            if path.is_symlink() or not path.resolve(strict=True).is_relative_to(base.resolve()):
                raise ValueError("检测到指向包外的链接")
            src = path.read_text(encoding="utf8")
            if not src.strip():
                raise ValueError("存在空文件")
            text = src.rstrip("\n") + "\n"
            if path.suffix in (".cmd", ".csv"):
                text = text.replace("\n", "\r\n")
            data = text.encode("utf-8-sig" if path.suffix == ".csv" else "utf-8")
            obj = zipfile.ZipInfo(SKILL + "/" + rel, (2020, 1, 1, 0, 0, 0))
            obj.create_system = 3
            obj.external_attr = 0o100644 << 16
            z.writestr(obj, data, compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(pack) as z:
        if z.testzip() or len(z.infolist()) != len(ALLOW):
            raise RuntimeError("压缩包校验失败")
    data = pack.read_bytes()
    archive = pack.with_suffix(".skill")
    archive.write_bytes(data)
    checksum = hashlib.sha256(data).hexdigest()
    (directory / "SHA256SUMS.txt").write_text(
        "".join(f"{checksum}  {p.name}\n" for p in (pack, archive)), encoding="ascii", newline="\n")
    print(f"{len(ALLOW)} files | SHA-256 {checksum}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir")
    build(parser.parse_args().output_dir)
