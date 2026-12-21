"""Optional live-browser smoke test. Run against an isolated local HTTPS guest server.

Install playwright, provision Chromium, then set IKRLS_BROWSER_EXECUTABLE if
using a custom executable. IKRLS_TEST_URL defaults to localhost:8765.
The test uploads only a synthetic PDF into a fresh browser context.
"""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright
from PIL import Image, ImageDraw, ImageFont
import io
BASE = os.getenv("IKRLS_TEST_URL", "https://127.0.0.1:8765").rstrip("/")
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=os.environ.get("IKRLS_BROWSER_EXECUTABLE"),headless=True,args=["--no-sandbox"])
    context=browser.new_context(ignore_https_errors=True,viewport={"width":1440,"height":900})
    page=context.new_page()
    errors=[]
    page.on("pageerror",lambda err: errors.append(str(err)))
    page.goto(BASE,wait_until="networkidle")
    page.get_by_text("Free guest workspace",exact=False).wait_for()
    if os.getenv("IKRLS_SCREENSHOTS"): page.screenshot(path=str(Path(os.environ["IKRLS_SCREENSHOTS"])/"workspace.png"),full_page=True)
    # Real uploaded scanned PDF, not a stub.
    image=Image.new("RGB",(1300,450),"white")
    d=ImageDraw.Draw(image); font=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",36)
    d.text((30,45),"Photosynthesis converts sunlight into chemical energy.",font=font,fill="black")
    d.text((30,110),"Chlorophyll absorbs light in plant chloroplasts.",font=font,fill="black")
    d.text((30,175),"The Calvin cycle fixes carbon dioxide into sugar.",font=font,fill="black")
    buf=io.BytesIO();image.save(buf,format="PDF")
    page.locator('input[aria-label="Upload study files"]').set_input_files({"name":"biology.pdf","mimeType":"application/pdf","buffer":buf.getvalue()})
    page.get_by_text("1 document(s) indexed.",exact=False).wait_for(timeout=25000)
    page.get_by_role("button",name="Start Learning").click()
    page.get_by_label("Question for IKRLS").fill("What is photosynthesis?")
    page.get_by_role("button",name="Send",exact=True).click()
    page.get_by_text("Evidence preview",exact=False).first.wait_for(timeout=25000)
    page.locator(".source-detail summary").first.click()
    assert "biology.pdf" in page.locator(".source-list").inner_text()
    page.get_by_label("Question for IKRLS").fill("Explain this in simple words")
    page.get_by_role("button",name="Send",exact=True).click()
    page.locator(".msg-row.ai").nth(1).wait_for()
    page.get_by_role("button",name="Regenerate").click()
    page.locator(".status-strip").wait_for(state="hidden")
    assert page.locator(".msg-row.ai").count()==2
    if os.getenv("IKRLS_SCREENSHOTS"): page.screenshot(path=str(Path(os.environ["IKRLS_SCREENSHOTS"])/"evidence-preview.png"),full_page=True)
    page.get_by_role("button",name="Study Workspace",exact=True).click()
    page.get_by_label("Learning activity").select_option("Quiz")
    page.get_by_label("biology.pdf",exact=True).check()
    page.get_by_role("button",name="Generate",exact=True).click()
    page.get_by_role("button",name="Submit Quiz").wait_for()
    # Select one option for each actual quiz question.
    for card in page.locator(".card").all():
        opts=card.locator(".btn-row button")
        if opts.count(): opts.first.click()
    page.get_by_role("button",name="Submit Quiz").click()
    assert page.locator(".result-score").is_visible()
    page.get_by_label("Learning activity").select_option("Evaluate")
    page.get_by_placeholder("What question are you answering?").fill("What does photosynthesis convert?")
    page.get_by_placeholder("Write your own explanation…").fill("Plants convert sunlight into chemical energy.")
    page.get_by_role("button",name="Generate",exact=True).click()
    page.get_by_text("Term overlap",exact=False).wait_for()
    second=browser.new_context(ignore_https_errors=True)
    other=second.new_page();other.goto(BASE,wait_until="networkidle")
    assert other.request.get(BASE + "/api/documents").json()==[]
    assert other.request.get(BASE + "/api/conversations").json()==[]
    second.close()
    page.get_by_role("button",name="Home",exact=True).click()
    page.set_viewport_size({"width":390,"height":844})
    if os.getenv("IKRLS_SCREENSHOTS"): page.screenshot(path=str(Path(os.environ["IKRLS_SCREENSHOTS"])/"mobile.png"),full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors
    print("PASS: desktop, scanned PDF upload, grounded evidence preview, follow-up, regenerate, quiz, score, evaluation, independent guest, mobile width; no JS exceptions")
    browser.close()
