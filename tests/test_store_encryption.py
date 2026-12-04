"""scripts/store.sh: the raw store is encrypted before it goes to the (public) release and decrypted on restore.

A fake ``gh`` keeps the release assets in a local folder, so nothing touches the network."""
from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BASH, OPENSSL = shutil.which("bash"), shutil.which("openssl")
pytestmark = pytest.mark.skipif(not (BASH and OPENSSL), reason="bash and openssl are needed")

FAKE_GH = r'''#!/usr/bin/env python3
import os, re, shutil, subprocess, sys
rel = os.environ["FAKE_RELEASE"]; a = sys.argv[1:]
os.makedirs(rel, exist_ok=True)
def assets(): return sorted(os.listdir(rel))
if a[:2] == ["release", "view"]:
    if not os.path.exists(rel + ".exists"): sys.exit(1)
    if "--json" in a: print("\n".join(assets()))
elif a[:2] == ["release", "create"]: open(rel + ".exists", "w").close()
elif a[:2] == ["release", "edit"]: open(rel + ".title", "w").write(a[a.index("--title") + 1])
elif a[:2] == ["release", "download"]:
    name = a[a.index("-p") + 1]; d = a[a.index("-D") + 1]
    if not os.path.exists(f"{rel}/{name}"): sys.exit(1)
    shutil.copy(f"{rel}/{name}", f"{d}/{name}")
elif a[:2] == ["release", "upload"]: shutil.copy(a[3], rel + "/" + os.path.basename(a[3]))
elif a[:2] == ["release", "delete-asset"]:
    if not os.path.exists(f"{rel}/{a[3]}"): sys.exit(1)
    os.remove(f"{rel}/{a[3]}")
elif a[0] == "api" and "PATCH" in a:
    old = a[a.index("-X") + 2].rsplit("/", 1)[1]; new = a[a.index("-f") + 1].split("=", 1)[1]
    os.rename(f"{rel}/{old}", f"{rel}/{new}")
elif a[0] == "api":
    print(re.search(r'name=="([^"]+)"', " ".join(a)).group(1))   # the "id" of an asset is its name
else: sys.exit(3)
'''


@pytest.fixture()
def env(tmp_path):
    bindir = tmp_path / "bin"; bindir.mkdir()
    gh = bindir / "gh"; gh.write_text(FAKE_GH); gh.chmod(0o755)
    work = tmp_path / "work"; work.mkdir()
    e = {"PATH": f"{bindir}:{os.environ['PATH']}", "HOME": str(tmp_path), "GITHUB_REPOSITORY": "o/r",
         "FAKE_RELEASE": str(tmp_path / "release"), "RAW_STORE_KEY": "correct horse battery staple"}
    return e, work, tmp_path / "release"


def store(e, work, *args, **over):
    return subprocess.run([BASH, str(ROOT / "scripts" / "store.sh"), *args], cwd=work, env={**e, **over}, capture_output=True, text=True, timeout=60)


def make_raw(work: Path, n=3):
    raw = work / "data" / "raw"; raw.mkdir(parents=True, exist_ok=True)
    for i in range(1, n + 1):
        (raw / f"{i}.html.gz").write_bytes(b"SECRET-PAGE-%d" % i)
    (raw / "_index.jsonl").write_text('{"tid": 1, "status": 200}\n')
    return raw


def plain_tar(path: Path, raw: Path):
    with tarfile.open(path, "w") as t:
        t.add(raw, arcname=".")


def test_save_encrypts_and_restore_decrypts(env):
    e, work, rel = env
    make_raw(work)
    assert store(e, work, "fresh").returncode == 0
    r = store(e, work, "save")
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.name for p in rel.iterdir()) == ["raw.tar.enc"]                 # no plain archive in the release
    blob = (rel / "raw.tar.enc").read_bytes()
    assert blob.startswith(b"Salted__") and b"SECRET-PAGE" not in blob and b"_index" not in blob and b"ustar" not in blob
    assert (Path(str(rel) + ".title")).read_text() == "raw-data (encrypted crawl store)"
    shutil.rmtree(work / "data")
    r = store(e, work, "restore")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (work / "data/raw/2.html.gz").read_bytes() == b"SECRET-PAGE-2" and (work / "restored_pages.txt").read_text().strip() == "3"
    assert not list(work.glob("store-plain.tar")) and not (work / "raw.tar.enc").exists()   # no plain copy is left behind


def test_wrong_key_restores_nothing_and_missing_key_is_refused(env):
    e, work, rel = env
    make_raw(work); store(e, work, "fresh"); assert store(e, work, "save").returncode == 0
    shutil.rmtree(work / "data")
    r = store(e, work, "restore", RAW_STORE_KEY="not the key")
    assert r.returncode != 0 and "cannot be decrypted" in r.stdout + r.stderr
    assert not list((work / "data" / "raw").glob("*"))
    r = store(e, work, "restore", RAW_STORE_KEY="")
    assert r.returncode != 0 and "RAW_STORE_KEY is not set" in r.stdout + r.stderr
    make_raw(work)
    (work / "restored_pages.txt").write_text("1")
    r = store(e, work, "save", RAW_STORE_KEY="")
    assert r.returncode != 0 and "RAW_STORE_KEY is not set" in r.stdout + r.stderr


def test_transition_uses_the_old_plain_archive_once_then_deletes_it(env):
    e, work, rel = env
    raw = make_raw(work)
    rel.mkdir(); (Path(str(rel) + ".exists")).write_text("")
    plain_tar(rel / "raw.tar", raw)                   # the old public archive
    (rel / "raw-next.tar").write_bytes(b"leftover of a dead run")
    shutil.rmtree(work / "data")
    r = store(e, work, "restore", RAW_STORE_KEY="")   # the plain archive needs no key
    assert r.returncode == 0 and "OLD, not encrypted" in r.stdout and (work / "data/raw/1.html.gz").exists()
    (work / "data/raw/4.html.gz").write_bytes(b"new")
    r = store(e, work, "save")
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.name for p in rel.iterdir()) == ["raw.tar.enc"]   # plain raw.tar and raw-next.tar are gone
    shutil.rmtree(work / "data")
    assert store(e, work, "restore").returncode == 0 and (work / "data/raw/4.html.gz").exists()


def test_a_second_save_replaces_the_encrypted_asset_and_keeps_one(env):
    e, work, rel = env
    make_raw(work); store(e, work, "fresh"); store(e, work, "save")
    (work / "data/raw/9.html.gz").write_bytes(b"more")
    store(e, work, "restore")   # sets restored_pages from the stored archive
    (work / "data/raw/9.html.gz").write_bytes(b"more")
    assert store(e, work, "save").returncode == 0
    assert sorted(p.name for p in rel.iterdir()) == ["raw.tar.enc"]


def test_fresh_start_is_refused_while_the_release_holds_a_store(env):
    e, work, rel = env
    assert store(e, work, "fresh").returncode == 0     # no release yet: fine
    make_raw(work); store(e, work, "save")
    r = store(e, work, "fresh")
    assert r.returncode != 0 and "already holds a store" in r.stdout + r.stderr


def test_merge_store_needs_the_key_before_it_uploads(env):
    e, work, rel = env
    r = subprocess.run([BASH, str(ROOT / "scripts" / "merge_store.sh")], cwd=work, env={**e, "RAW_STORE_KEY": ""}, capture_output=True, text=True, timeout=60)
    out = r.stdout + r.stderr
    assert r.returncode != 0 and not any(w in out for w in ("command not found", "unbound variable", "syntax error", "Traceback"))


def test_new_archives_use_600000_iterations_and_old_ones_still_restore(env):
    e, work, rel = env
    raw = make_raw(work)
    store(e, work, "fresh")
    assert store(e, work, "save").returncode == 0
    dec = lambda *extra: subprocess.run([OPENSSL, "enc", "-d", "-aes-256-cbc", "-pbkdf2", *extra, "-pass", "env:RAW_STORE_KEY",
                                         "-in", str(rel / "raw.tar.enc"), "-out", str(work / "x.tar")], env=e, capture_output=True)
    assert dec("-iter", "600000").returncode == 0 and tarfile.is_tarfile(work / "x.tar")
    # an archive written before the change (openssl default iterations, same key)
    plain_tar(work / "old.tar", raw)
    subprocess.run([OPENSSL, "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-pass", "env:RAW_STORE_KEY", "-in", str(work / "old.tar"),
                    "-out", str(rel / "raw.tar.enc")], env=e, check=True)
    (work / "old.tar").unlink(); (work / "x.tar").unlink()
    shutil.rmtree(work / "data")
    r = store(e, work, "restore")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (work / "data/raw/1.html.gz").read_bytes() == b"SECRET-PAGE-1"
    assert store(e, work, "save").returncode == 0                           # the next save re-encrypts with 600 000
    assert dec("-iter", "600000").returncode == 0 and tarfile.is_tarfile(work / "x.tar")
