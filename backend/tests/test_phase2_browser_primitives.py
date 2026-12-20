import pytest
import os
from pathlib import Path
from backend.execution.browser import BrowserManager
from backend.execution.primitives import BrowserPrimitives
from backend.core.config import settings

@pytest.mark.asyncio
async def test_multi_tab_lifecycle():
    browser = BrowserManager.get_instance()
    await browser.get_page()

    # 1. Create a new tab with about:blank
    tab_info = await browser.create_tab("about:blank")
    assert tab_info["total_tabs"] >= 2
    assert tab_info["tab_index"] >= 1

    # 2. Get tabs list
    tabs = await browser.get_tabs()
    assert len(tabs) >= 2
    assert any(t["is_active"] for t in tabs)

    # 3. Switch back to tab 0
    switch_res = await browser.switch_tab(0)
    assert switch_res["success"] is True
    assert switch_res["tab_index"] == 0

    # 4. Close tab 1
    close_res = await browser.close_tab(1)
    assert close_res["success"] is True

@pytest.mark.asyncio
async def test_navigation_back_forward_reload():
    fixture1 = Path("/tmp/bennie_page1.html")
    fixture2 = Path("/tmp/bennie_page2.html")
    fixture1.write_text("<html><head><title>Page 1</title></head><body><h1>One</h1></body></html>")
    fixture2.write_text("<html><head><title>Page 2</title></head><body><h1>Two</h1></body></html>")

    browser = BrowserManager.get_instance()
    page = await browser.get_page()

    # Navigate to page 1
    await BrowserPrimitives.navigate(page, f"file://{fixture1}")
    assert "Page 1" in await page.title()

    # Navigate to page 2
    await BrowserPrimitives.navigate(page, f"file://{fixture2}")
    assert "Page 2" in await page.title()

    # Back
    back_res = await BrowserPrimitives.go_back(page)
    assert back_res["success"] is True
    assert "Page 1" in await page.title()

    # Forward
    fwd_res = await BrowserPrimitives.go_forward(page)
    assert fwd_res["success"] is True
    assert "Page 2" in await page.title()

    # Reload
    reload_res = await BrowserPrimitives.reload(page)
    assert reload_res["success"] is True
    assert "Page 2" in await page.title()

    fixture1.unlink(missing_ok=True)
    fixture2.unlink(missing_ok=True)

@pytest.mark.asyncio
async def test_dropdowns_native_and_custom():
    fixture = Path("/tmp/bennie_dropdown.html")
    fixture.write_text("""
    <html><body>
        <select id="country-select">
            <option value="us">United States</option>
            <option value="ca">Canada</option>
            <option value="jp">Japan</option>
        </select>
        
        <div id="custom-dropdown">
            <button id="dd-toggle">Choose City</button>
            <div id="dd-menu" style="display:none;">
                <button id="opt-tokyo" onclick="document.getElementById('dd-toggle').innerText='Tokyo'">Tokyo</button>
            </div>
        </div>
        <script>
            document.getElementById('dd-toggle').onclick = () => {
                document.getElementById('dd-menu').style.display = 'block';
            };
        </script>
    </body></html>
    """)

    browser = BrowserManager.get_instance()
    page = await browser.get_page()
    await BrowserPrimitives.navigate(page, f"file://{fixture}")

    # 1. Native select
    sel_res = await BrowserPrimitives.select_option(page, "#country-select", value="jp")
    assert sel_res["success"] is True
    val = await page.locator("#country-select").input_value()
    assert val == "jp"

    # 2. Custom dropdown
    custom_res = await BrowserPrimitives.select_custom_dropdown(page, "#dd-toggle", "#opt-tokyo")
    assert custom_res["success"] is True
    toggle_text = await page.locator("#dd-toggle").inner_text()
    assert toggle_text == "Tokyo"

    fixture.unlink(missing_ok=True)

@pytest.mark.asyncio
async def test_dialog_and_modal_handling():
    fixture = Path("/tmp/bennie_dialog.html")
    fixture.write_text("""
    <html><body>
        <button id="alert-btn" onclick="alert('Bennie verification alert')">Trigger Alert</button>
        <button id="confirm-btn" onclick="window.confirmResult = confirm('Are you sure?')">Trigger Confirm</button>
    </body></html>
    """)

    browser = BrowserManager.get_instance()
    page = await browser.get_page()
    await BrowserPrimitives.navigate(page, f"file://{fixture}")

    # Click alert button -> handled automatically by dialog listener
    await BrowserPrimitives.click(page, "#alert-btn")
    last_d = browser.get_last_dialog()
    assert last_d is not None
    assert "Bennie verification alert" in last_d["message"]

    # Click confirm button -> accepted automatically
    await BrowserPrimitives.click(page, "#confirm-btn")
    confirm_val = await page.evaluate("() => window.confirmResult")
    assert confirm_val is True

    fixture.unlink(missing_ok=True)

@pytest.mark.asyncio
async def test_scroll_and_infinite_pagination():
    fixture = Path("/tmp/bennie_scroll.html")
    fixture.write_text("""
    <html><body style="min-height: 2000px;">
        <h1>Top</h1>
        <div style="height: 1500px;">Long Content</div>
        <div id="footer">Footer Reachable</div>
    </body></html>
    """)

    browser = BrowserManager.get_instance()
    page = await browser.get_page()
    await BrowserPrimitives.navigate(page, f"file://{fixture}")

    scroll_res = await BrowserPrimitives.scroll_to_bottom(page, max_scrolls=3)
    assert scroll_res["success"] is True
    assert scroll_res["final_height"] >= 2000

    fixture.unlink(missing_ok=True)

@pytest.mark.asyncio
async def test_file_download_handling():
    fixture = Path("/tmp/bennie_download.html")
    fixture.write_text("""
    <html><body>
        <a id="dl-link" href="data:text/plain;charset=utf-8,Bennie%20Verified%20Export%20Data" download="bennie_report.txt">Download Report</a>
    </body></html>
    """)

    browser = BrowserManager.get_instance()
    page = await browser.get_page()
    await BrowserPrimitives.navigate(page, f"file://{fixture}")

    dl_res = await BrowserPrimitives.download_file(page, "#dl-link", target_filename="test_download.txt")
    assert dl_res["success"] is True
    assert dl_res["filename"] == "test_download.txt"
    assert os.path.exists(dl_res["path"])
    assert dl_res["size_bytes"] > 0

    # Cleanup downloaded file
    if os.path.exists(dl_res["path"]):
        os.remove(dl_res["path"])
    fixture.unlink(missing_ok=True)

@pytest.mark.asyncio
async def test_user_takeover_control():
    browser = BrowserManager.get_instance()
    assert browser.is_user_takeover() is False

    browser.set_user_takeover(True)
    assert browser.is_user_takeover() is True

    status = await browser.get_status()
    assert status["user_takeover"] is True

    browser.set_user_takeover(False)
    assert browser.is_user_takeover() is False

