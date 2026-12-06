import pytest
from unittest.mock import AsyncMock, MagicMock
from fastapi.testclient import TestClient

from yt_autosub.server import app
from yt_autosub.uploader import wait_for_upload_transfer_complete


@pytest.mark.asyncio
async def test_wait_for_upload_transfer_waits_until_complete():
    page = MagicMock()
    page.is_closed.return_value = False
    # Simulate: 9% -> 51% -> Upload complete
    page.evaluate = AsyncMock(side_effect=[
        {"dialogOpen": True, "hasProgress": True, "labelText": "Đang tải lên 9% ...", "barValue": 9, "isUploadingAttr": True, "hasErrorAttr": False, "errText": ""},
        {"dialogOpen": True, "hasProgress": True, "labelText": "Đang tải lên 51% ...", "barValue": 51, "isUploadingAttr": True, "hasErrorAttr": False, "errText": ""},
        {"dialogOpen": True, "hasProgress": True, "labelText": "Đã tải lên xong ... Đang xử lý", "barValue": 100, "isUploadingAttr": False, "hasErrorAttr": False, "errText": ""},
    ])

    ok, err = await wait_for_upload_transfer_complete(page, account_id="test_acc")
    assert ok is True
    assert err is None
    assert page.evaluate.await_count == 3


@pytest.mark.asyncio
async def test_wait_for_upload_transfer_detects_error():
    page = MagicMock()
    page.is_closed.return_value = False
    page.evaluate = AsyncMock(return_value={
        "dialogOpen": True,
        "hasProgress": True,
        "labelText": "Tải lên không thành công",
        "barValue": 35,
        "isUploadingAttr": False,
        "hasErrorAttr": True,
        "errText": "Daily upload limit reached",
    })

    ok, err = await wait_for_upload_transfer_complete(page, account_id="test_acc")
    assert ok is False
    assert "Daily upload limit reached" in err


def test_diagnostic_endpoints():
    client = TestClient(app)

    page_res = client.get("/diagnostic")
    assert page_res.status_code == 200
    assert "Admin Browser Diagnostic Console" in page_res.text

    acc_res = client.get("/api/v1/diagnostic/accounts")
    assert acc_res.status_code == 200
    assert "accounts" in acc_res.json()

    sess_res = client.get("/api/v1/diagnostic/sessions")
    assert sess_res.status_code == 200
    data = sess_res.json()
    assert "sessions" in data
    assert "active_uploads" in data

    logs_res = client.get("/api/v1/diagnostic/logs")
    assert logs_res.status_code == 200
    assert "screenshots" in logs_res.json()

    # Unknown session should return 404
    scan_404 = client.post("/api/v1/diagnostic/session/nonexistent/scan-interrupted")
    assert scan_404.status_code == 404

    resume_404 = client.post(
        "/api/v1/diagnostic/session/nonexistent/resume-upload",
        json={"row_index": 0, "video_path": "README.md"},
    )
    assert resume_404.status_code == 404


@pytest.mark.asyncio
async def test_scan_interrupted_uploads_parses_filename():
    from yt_autosub.stream_manager import StreamingAuthSession

    sess = StreamingAuthSession("diag_test", "usr_1", "acc1", mode="diagnostic")
    sess.page = MagicMock()
    sess.page.is_closed.return_value = False
    sess.page.evaluate = AsyncMock(return_value=[
        {
            "row_index": 2,
            "title": "¿Y si Freud tenía razón?",
            "text": "Quá trình tải lên bị gián đoạn\nNhấp vào \"Tiếp tục tải lên\" rồi chọn video_1795257522442.mp4 để tải tệp lên",
            "can_resume": True,
            "can_cancel": False,
            "is_interrupted": True,
            "is_uploading": False,
        }
    ])

    items = await sess.scan_interrupted_uploads()
    assert len(items) == 1
    assert items[0]["row_index"] == 2
    assert items[0]["can_resume"] is True
    assert items[0]["expected_filename"] == "video_1795257522442.mp4"


@pytest.mark.asyncio
async def test_queue_validation_error_marks_job_failed():
    import asyncio
    from yt_autosub.queue_manager import UploadQueueManager

    mgr = UploadQueueManager(concurrency=1)
    mgr.start_workers()
    try:
        job = mgr.create_job(
            job_id="bad_file_job",
            user_id="usr_1",
            account_aliases=["acc1"],
            video_path="/tmp/definitely_does_not_exist_123456.mp4",
            title="Missing Video Test",
        )
        await asyncio.wait_for(mgr.queue.join(), timeout=5)
        assert job.status == "failed"
        assert job.tasks[0].status == "failed"
        assert job.tasks[0].error_message is not None
    finally:
        mgr._running = False
        for w in mgr.workers:
            w.cancel()


@pytest.mark.asyncio
async def test_is_video_still_draft_helper():
    from yt_autosub.uploader import _is_video_still_draft

    page = MagicMock()
    page.url = "https://studio.youtube.com/channel/UC123/videos/upload"
    rows_loc = MagicMock()
    rows_loc.count = AsyncMock(return_value=1)
    page.locator.return_value = rows_loc
    page.evaluate = AsyncMock(return_value=True)
    assert await _is_video_still_draft(page, "https://youtu.be/S85e81BD4X4", "El escándalo de la cocaína") is True

    page.evaluate = AsyncMock(return_value=False)
    assert await _is_video_still_draft(page, "https://youtu.be/S85e81BD4X4", "El escándalo de la cocaína") is False


@pytest.mark.asyncio
async def test_find_and_click_publish_anyway_clicks_secondary_not_confirm():
    from yt_autosub.uploader import _find_and_click_publish_anyway

    page = MagicMock()
    btn_mock = MagicMock()
    btn_mock.count = AsyncMock(return_value=1)
    btn_mock.is_visible = AsyncMock(return_value=True)
    btn_mock.inner_text = AsyncMock(return_value="Vẫn xuất bản")
    btn_mock.click = AsyncMock()

    loc_mock = MagicMock()
    loc_mock.first = btn_mock
    loc_mock.count = AsyncMock(return_value=1)
    loc_mock.nth.return_value = btn_mock
    page.locator.return_value = loc_mock

    assert await _find_and_click_publish_anyway(page, "acc1") is True
    btn_mock.click.assert_awaited_once()
    selector_used = page.locator.call_args[0][0]
    assert "#confirm-button" not in selector_used


@pytest.mark.asyncio
async def test_find_and_click_publish_anyway_uses_fixed_safe_fallback():
    from yt_autosub.uploader import _find_and_click_publish_anyway

    page = MagicMock()
    btn_mock = MagicMock()
    btn_mock.count = AsyncMock(return_value=0)
    loc_mock = MagicMock()
    loc_mock.first = btn_mock
    loc_mock.count = AsyncMock(return_value=0)
    page.locator.return_value = loc_mock
    page.evaluate = AsyncMock(return_value={"clicked": "Vẫn xuất bản", "mode": "secondary"})

    assert await _find_and_click_publish_anyway(page, "acc1") is True
    js_arg = page.evaluate.call_args[0][0]
    assert "offsetParent" not in js_arg
    assert "getBoundingClientRect" in js_arg


@pytest.mark.asyncio
async def test_handoff_for_verification_keeps_browser_open_and_marks_job():
    from yt_autosub.queue_manager import UploadQueueManager
    from yt_autosub.stream_manager import session_manager
    from yt_autosub.models import UploadResult
    from unittest.mock import patch

    ctx = MagicMock()
    page = MagicMock()
    page.is_closed.return_value = False
    page.set_viewport_size = AsyncMock()
    page.url = "https://studio.youtube.com/channel/UC123"

    sess = await session_manager.handoff_for_verification("usr_v", "acc1", ctx, page)
    try:
        assert sess.mode == "verify"
        assert sess.status == "needs_verification"
        assert sess.session_id.startswith("verify_")

        # Cleanup watcher tasks without purging/failing
        mgr = UploadQueueManager(concurrency=1)
        mgr.start_workers()
        try:
            mock_res = UploadResult(
                account_id="usr_v_acc1",
                video_path="/tmp/v.mp4",
                title="Verify Test",
                success=False,
                verification_required=True,
                verification_session_id=sess.session_id,
                verification_url=f"/diagnostic?session={sess.session_id}",
                error_message="Google account verification required",
            )
            with patch("yt_autosub.queue_manager.VideoUploadTask") as task_cls, \
                 patch("yt_autosub.queue_manager.upload_video", new=AsyncMock(return_value=mock_res)):
                task_cls.return_value = MagicMock()
                job = mgr.create_job(
                    job_id="verify_job_1",
                    user_id="usr_v",
                    account_aliases=["acc1"],
                    video_path="/tmp/v.mp4",
                    title="Verify Test",
                )
                import asyncio
                await asyncio.wait_for(mgr.queue.join(), timeout=5)
                assert job.status == "needs_verification"
                assert job.tasks[0].status == "needs_verification"
                assert job.tasks[0].verification_session_id == sess.session_id
        finally:
            mgr._running = False
            for w in mgr.workers:
                w.cancel()
    finally:
        sess._running = False
        if sess._stream_task:
            sess._stream_task.cancel()
        if sess._auth_task:
            sess._auth_task.cancel()
        session_manager.sessions.pop(sess.session_id, None)


@pytest.mark.asyncio
async def test_select_playlists_checks_item_and_verifies_dialog_closes():
    from yt_autosub.uploader import select_playlists

    page = MagicMock()

    trigger = MagicMock()
    trigger.count = AsyncMock(return_value=1)
    trigger.scroll_into_view_if_needed = AsyncMock()
    trigger.click = AsyncMock()

    paper_dialog = MagicMock()
    paper_dialog.wait_for = AsyncMock()

    search_input = MagicMock()
    search_input.count = AsyncMock(return_value=0)
    search_input.is_visible = AsyncMock(return_value=False)

    done_btn = MagicMock()
    done_btn.count = AsyncMock(return_value=1)
    done_btn.scroll_into_view_if_needed = AsyncMock()
    done_btn.click = AsyncMock()

    dialog = MagicMock()
    dialog.wait_for = AsyncMock()

    def dialog_locator(sel):
        loc = MagicMock()
        if "search" in sel:
            loc.first = search_input
        else:
            loc.first = done_btn
        return loc

    dialog.locator.side_effect = dialog_locator

    def page_locator(sel):
        loc = MagicMock()
        if "ytcp-video-metadata-playlists" in sel:
            loc.first = trigger
        elif "tp-yt-paper-dialog" in sel:
            loc.first = paper_dialog
        else:
            loc.first = dialog
        return loc

    page.locator.side_effect = page_locator
    # 1st evaluate: _try_check_playlist -> found & checked
    # 2nd evaluate: _is_playlist_dialog_open -> True (before Done click)
    # 3rd evaluate: _is_playlist_dialog_open -> False (closed after Done click!)
    # 4th evaluate: final safety check -> False
    page.evaluate = AsyncMock(side_effect=[
        {"found": True, "alreadyChecked": False, "matched": "best music"},
        True,
        False,
        False,
    ])
    page.keyboard = MagicMock()
    page.keyboard.press = AsyncMock()

    await select_playlists(page, "acc1", ["Best Music"])
    done_btn.click.assert_awaited_once()
    page.keyboard.press.assert_not_awaited()


@pytest.mark.asyncio
async def test_select_playlists_falls_back_to_escape_if_dialog_stays_open():
    from yt_autosub.uploader import select_playlists

    page = MagicMock()

    trigger = MagicMock()
    trigger.count = AsyncMock(return_value=1)
    trigger.scroll_into_view_if_needed = AsyncMock()
    trigger.click = AsyncMock()

    paper_dialog = MagicMock()
    paper_dialog.wait_for = AsyncMock()

    search_input = MagicMock()
    search_input.count = AsyncMock(return_value=0)
    search_input.is_visible = AsyncMock(return_value=False)

    done_btn = MagicMock()
    done_btn.count = AsyncMock(return_value=1)
    done_btn.scroll_into_view_if_needed = AsyncMock()
    done_btn.click = AsyncMock()

    dialog = MagicMock()
    dialog.wait_for = AsyncMock()
    dialog.locator.side_effect = lambda sel: MagicMock(first=search_input if "search" in sel else done_btn)

    def page_locator(sel):
        if "ytcp-video-metadata-playlists" in sel:
            return MagicMock(first=trigger)
        if "tp-yt-paper-dialog" in sel:
            return MagicMock(first=paper_dialog)
        return MagicMock(first=dialog)

    page.locator.side_effect = page_locator
    # 1st: _try_check_playlist -> found
    # 2nd: _is_playlist_dialog_open -> True (attempt 0)
    # 3rd: _is_playlist_dialog_open -> True (attempt 1 -> DOM click eval next)
    # 4th: DOM click eval -> None
    # 5th: _is_playlist_dialog_open -> True (attempt 2 -> DOM click eval next)
    # 6th: DOM click eval -> None
    # 7th: final _is_playlist_dialog_open -> True -> Escape #1
    # 8th: re-check _is_playlist_dialog_open -> False
    page.evaluate = AsyncMock(side_effect=[
        {"found": True, "alreadyChecked": True, "matched": "best music"},
        True,
        True,
        None,
        True,
        None,
        True,
        False,
    ])
    page.keyboard = MagicMock()
    page.keyboard.press = AsyncMock()

    await select_playlists(page, "acc1", ["Best Music"])
    done_btn.click.assert_awaited_once()
    page.keyboard.press.assert_awaited_once_with("Escape")


@pytest.mark.asyncio
async def test_select_playlists_auto_creates_missing_playlist():
    from yt_autosub.uploader import select_playlists

    page = MagicMock()

    trigger = MagicMock()
    trigger.count = AsyncMock(return_value=1)
    trigger.scroll_into_view_if_needed = AsyncMock()
    trigger.click = AsyncMock()

    paper_dialog = MagicMock()
    paper_dialog.wait_for = AsyncMock()

    search_input = MagicMock()
    search_input.count = AsyncMock(return_value=0)
    search_input.is_visible = AsyncMock(return_value=False)

    new_btn = MagicMock()
    new_btn.count = AsyncMock(return_value=1)
    new_btn.scroll_into_view_if_needed = AsyncMock()
    new_btn.click = AsyncMock()

    menu_item = MagicMock()
    menu_item.count = AsyncMock(return_value=1)
    menu_item.is_visible = AsyncMock(return_value=True)
    menu_item.click = AsyncMock()

    title_box = MagicMock()
    title_box.wait_for = AsyncMock()
    title_box.click = AsyncMock()

    create_btn = MagicMock()
    create_btn.wait_for = AsyncMock()
    create_btn.evaluate = AsyncMock(return_value=False)
    create_btn.click = AsyncMock()

    done_btn = MagicMock()
    done_btn.count = AsyncMock(return_value=1)
    done_btn.scroll_into_view_if_needed = AsyncMock()
    done_btn.click = AsyncMock()

    dialog = MagicMock()
    dialog.wait_for = AsyncMock()

    def dialog_locator(sel):
        if "search" in sel:
            return MagicMock(first=search_input)
        if "new-playlist-button" in sel:
            return MagicMock(first=new_btn)
        return MagicMock(first=done_btn)

    dialog.locator.side_effect = dialog_locator

    def page_locator(sel):
        if "ytcp-video-metadata-playlists" in sel:
            return MagicMock(first=trigger)
        if "tp-yt-paper-dialog" in sel:
            return MagicMock(first=paper_dialog)
        if "new_playlist" in sel or "text-item-0" in sel:
            return MagicMock(first=menu_item)
        if "#textbox" in sel:
            return MagicMock(first=title_box)
        if "#create-button" in sel:
            return MagicMock(first=create_btn)
        return MagicMock(first=dialog)

    page.locator.side_effect = page_locator
    # 1st: _try_check_playlist -> not found
    # 2nd: _try_check_playlist after creation -> found & checked
    # 3rd: _is_playlist_dialog_open -> True
    # 4th: _is_playlist_dialog_open after Done -> False
    # 5th: final _is_playlist_dialog_open -> False
    page.evaluate = AsyncMock(side_effect=[
        {"found": False},
        {"found": True, "alreadyChecked": False, "matched": "new auto playlist"},
        True,
        False,
        False,
    ])
    page.keyboard = MagicMock()
    page.keyboard.press = AsyncMock()
    page.keyboard.type = AsyncMock()

    await select_playlists(page, "acc1", ["New Auto Playlist"])

    new_btn.click.assert_awaited_once()
    menu_item.click.assert_awaited_once()
    page.keyboard.type.assert_awaited_once_with("New Auto Playlist")
    create_btn.click.assert_awaited_once()
    done_btn.click.assert_awaited_once()
