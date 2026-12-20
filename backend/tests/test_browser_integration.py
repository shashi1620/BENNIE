import pytest
import os
from pathlib import Path
from backend.execution.browser import BrowserManager
from backend.execution.primitives import BrowserPrimitives
from backend.perception.dom_extractor import DOMExtractor
from backend.verification.engine import VerdictEngine
from backend.verification.engine import VerificationStatus

@pytest.mark.asyncio
async def test_real_browser_primitives_and_dom_extraction():
    # Create temporary local HTML fixture
    html_content = """
    <!DOCTYPE html>
    <html>
    <head><title>Bennie Test Environment</title></head>
    <body>
        <h1>Welcome to Bennie Testbench</h1>
        <button id="btn1" name="action_btn">Search Records</button>
        <input id="input1" placeholder="Enter query" value="" />
        <a href="#details" role="link">View Details</a>
    </body>
    </html>
    """
    fixture_path = Path("/tmp/bennie_test_fixture.html")
    with open(fixture_path, "w", encoding="utf-8") as f:
        f.write(html_content)

    browser = BrowserManager.get_instance()
    page = await browser.get_page()

    # 1. Test Navigation
    file_url = f"file://{fixture_path}"
    nav_res = await BrowserPrimitives.navigate(page, file_url)
    assert nav_res["success"] is True
    assert "Bennie Test Environment" in nav_res["title"]

    # 2. Test DOM Extraction
    elements = await DOMExtractor.extract_interactive_elements(page)
    assert len(elements) >= 3
    tags = [e.tag for e in elements]
    assert "button" in tags
    assert "input" in tags
    assert "a" in tags

    # 3. Test Fill primitive
    fill_res = await BrowserPrimitives.fill(page, "#input1", "Autonomous Browser Agent")
    assert fill_res["success"] is True

    # 4. Test Verification Engine on Fill
    verdict_engine = VerdictEngine()
    # verify_claim is for claim verification - we test with a simple claim
    ver_res = await verdict_engine.verify_claim(
        claim="Input value was set to 'Autonomous Browser Agent'",
        evidence=["Input field #input1 contains 'Autonomous Browser Agent'"],
        domain="testing",
    )
    assert ver_res.status == VerificationStatus.VERIFIED

    # 5. Test Screenshot
    shot_path = "/tmp/bennie_test_screenshot.png"
    await BrowserPrimitives.capture_screenshot(page, shot_path)
    assert os.path.exists(shot_path)
    assert os.path.getsize(shot_path) > 1000

    # Cleanup
    if os.path.exists(fixture_path):
        os.remove(fixture_path)
    if os.path.exists(shot_path):
        os.remove(shot_path)
