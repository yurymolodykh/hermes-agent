from tests.hermes_acl.test_exchange_write_authorship import (  # noqa: F401
    _upload, _isolated_home, multi_user, registry, profile_homes, fs_client_factory,
)

def test_legacy_root_dir_variants(fs_client_factory, multi_user, registry, profile_homes, _isolated_home):
    ex = _isolated_home / "shared"
    legacy = ex / "old-deliverables"
    legacy.mkdir(parents=True, exist_ok=True)
    (legacy / "a.txt").write_text("a", encoding="utf-8")
    c = fs_client_factory("alice")
    print("R1 delete file inside legacy root dir ->", c.request("DELETE", "/api/files", json={"path": str(legacy / "a.txt")}).status_code)
    print("R2 upload new file into legacy root dir ->", c.request("POST", "/api/files/upload", json={"path": str(legacy / "b.txt"), "data_url": "data:text/plain;base64,Qg=="}).status_code)

def test_mkdir_on_existing_neighbour_folder(fs_client_factory, multi_user, registry, profile_homes, _isolated_home):
    ex = _isolated_home / "shared"
    (ex / "person_bob").mkdir(parents=True, exist_ok=True)
    r = fs_client_factory("alice").post("/api/files/mkdir", json={"path": str(ex / "person_bob")})
    print("R3 mkdir onto existing neighbour folder ->", r.status_code, (r.text or "")[:80])
    print("R4 created person_alice/person_bob:", (ex / "person_alice" / "person_bob").is_dir())
