from __future__ import annotations

from tests.conftest import ADMIN_CODE, ADMIN_UI_CODE, OPERATOR_CODE


def test_db_browser_requires_its_own_code(client) -> None:
    locked = client.get("/yayoadmin/user/list", follow_redirects=False)
    assert locked.status_code == 302
    assert locked.headers["location"].endswith("/yayoadmin/login")

    for wrong in (OPERATOR_CODE, ADMIN_CODE, ""):
        denied = client.post("/yayoadmin/login", data={"username": wrong})
        assert denied.status_code == 400
        assert "코드가 맞지 않습니다" in denied.text

    entered = client.post("/yayoadmin/login", data={"username": ADMIN_UI_CODE}, follow_redirects=False)
    assert entered.status_code == 302

    users = client.get("/yayoadmin/user/list")
    assert users.status_code == 200
    assert "관리자" in users.text
    assert "오퍼레이터1" in users.text

    edits = client.get("/yayoadmin/issue-edit/list")
    assert edits.status_code == 200
    assert "이슈 수정" in edits.text

    logout = client.get("/yayoadmin/logout", follow_redirects=False)
    assert logout.status_code == 302
    again = client.get("/yayoadmin/user/list", follow_redirects=False)
    assert again.status_code == 302


def test_db_browser_stays_out_of_the_api_schema(client) -> None:
    schema = client.get("/openapi.json")
    assert schema.status_code == 200
    assert "/yayoadmin" not in schema.text
