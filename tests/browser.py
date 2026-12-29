"""Drive the reader offline with deterministic PCM and collect Chrome's V8 ranges."""

import json
import os
import time
import wave
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path("screen_reader/static").resolve()
ORIGIN = "http://localhost"
ASSETS = {
    ORIGIN + "/static/" + path.name: path for path in STATIC.iterdir() if path.is_file()
}
TEXT = "🍏 Café. Pay **$12.50** now."
RATE = 24000
PCM = b"\x00\x20\x00\xe0" * (RATE // 2)


def respond(route):
    url = route.request.url
    if url == ORIGIN + "/api/voices":
        route.fulfill(json={"voices": ["danny", "eleanor"], "default": "eleanor"})
    elif url == ORIGIN + "/":
        route.fulfill(path=STATIC / "index.html")
    elif url in ASSETS:
        route.fulfill(path=ASSETS[url])
    else:
        route.abort()


def serve(socket, raw, requests):
    request = json.loads(raw)
    requests.append(request)
    text = request["text"]
    if text == "Disconnect":
        socket.close()
        return
    if text == "Busy":
        socket.send(json.dumps({"type": "error", "message": "Server busy"}))
        return
    socket.send(
        json.dumps(
            {"type": "format", "sampleRate": RATE, "channels": 1, "bitsPerSample": 16}
        )
    )
    if text == "Invalid PCM":
        socket.send(b"\x00")
        return

    # Hold back the second chunk of longer requests until the user clicks ahead.
    pairs = [[(5, 10), (12, 15)], [(18, 24), (27, 30)]]
    if request.get("resumeByte"):
        pairs = pairs[1:]
    for i, pair in enumerate(pairs):
        if i == 1 and text != TEXT:
            return
        words = [
            {
                "beginByte": start,
                "endByte": end,
                "beginSample": j * RATE // 2,
                "endSample": (j + 1) * RATE // 2,
            }
            for j, (start, end) in enumerate(pair)
        ]
        socket.send(
            json.dumps({"type": "chunk", "sampleOffset": i * RATE, "words": words})
        )
        socket.send(PCM)
    for kind in ("audio_done", "done"):
        socket.send(json.dumps({"type": kind}))
    socket.close()


def exercise(page):
    requests = []
    page.route("**/*", respond)
    page.route_web_socket(
        "**/api/tts/ws",
        lambda ws: ws.on_message(lambda data: serve(ws, data, requests)),
    )
    page.goto(ORIGIN)
    expect(page.locator("#voice-select")).to_have_value("eleanor")
    page.select_option("#voice-select", "danny")
    page.click("#sidebar-toggle")
    expect(page.locator("#sidebar-toggle")).to_have_attribute("aria-expanded", "false")
    page.click("#sidebar-toggle")
    status = page.locator("#status-text")
    error = page.locator("#form-error")
    words = page.locator(".word")

    def submit(text):
        page.fill("#text-input", text)
        page.click("#generate-btn")

    for text, message in [
        (" ", "Paste some text"),
        ("Busy", "Server busy"),
        ("Disconnect", "Connection closed"),
        ("Invalid PCM", "Incomplete PCM"),
    ]:
        submit(text)
        expect(error).to_contain_text(message)
        expect(page.locator("#text-input")).to_be_enabled()

    submit(TEXT + " More.")
    expect(status).to_have_text("Playing live")
    page.click("#stop-btn")
    expect(status).to_have_text("Cancelled")
    submit(TEXT + " More.")
    expect(status).to_have_text("Playing live")
    expect(words).to_have_text(["Café", "Pay"])
    # Click inside the price in the unspoken text node after an emoji and accent.
    x, y = page.locator(".source-text").evaluate("""el => {
        const node = el.lastChild, pos = node.data.indexOf('50');
        const range = new Range();
        range.setStart(node, pos);
        range.setEnd(node, pos + 1);
        const box = range.getBoundingClientRect();
        return [box.x + box.width/2, box.y + box.height/2];
    }""")
    page.mouse.click(x, y)
    expect(words).to_have_text(["$12.50", "now"])
    assert requests[-1]["resumeByte"] in (22, 23)
    assert requests[-1]["voice"] == "danny"
    expect(status).to_contain_text("Finished")

    # Record changes in the page so a busy CI runner cannot miss a short word
    # between Playwright assertions.
    page.evaluate("""() => {
        window.highlights = [];
        new MutationObserver(() => {
            const current = document.querySelector('.word.active');
            if (current) window.highlights.push(current.textContent);
        }).observe(document.querySelector('#reader-lines'), {
            subtree: true, attributes: true, attributeFilter: ['class']
        });
    }""")
    submit(TEXT)
    expect(error).to_be_hidden()
    expect(words).to_have_text(["Café", "Pay", "$12.50", "now"])
    expect(status).to_contain_text("Finished")
    assert "$12.50" in page.evaluate("window.highlights")
    expect(page.locator(".word.read")).to_have_count(4)
    assert requests[-1] == {"text": TEXT, "voice": "danny"}
    with page.expect_download() as download:
        page.click("#download-link")
    with wave.open(str(download.value.path())) as audio:
        assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (
            RATE,
            1,
            2,
        )
        assert audio.readframes(audio.getnframes()) == PCM + PCM

    count = len(requests)
    page.fill("#speed-slider", "1.5")
    words.nth(2).click()
    expect(status).to_have_text("Playing")
    page.click("#play-btn")
    expect(status).to_have_text("Paused")
    assert page.locator("#final-audio").evaluate("audio => audio.playbackRate") == 1.5
    page.fill("#seek-slider", "0")
    expect(page.locator(".word.active")).to_have_text("Café")
    expect(page.locator(".word.read")).to_have_count(0)
    page.click("#play-btn")
    expect(status).to_contain_text("Finished")
    assert len(requests) == count


def run():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel=os.getenv("BROWSER_CHANNEL", "chrome"), chromium_sandbox=True
        )
        page = browser.new_page(offline=True)
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", errors.append)
        session = page.context.new_cdp_session(page)
        session.send("Profiler.enable")
        session.send(
            "Profiler.startPreciseCoverage", {"callCount": True, "detailed": True}
        )
        exercise(page)
        assert not errors, errors
        entries = session.send("Profiler.takePreciseCoverage")["result"]
        browser.close()

    if directory := os.getenv("NODE_V8_COVERAGE"):
        sources = {
            url: path.as_uri()
            for url, path in ASSETS.items()
            if path.suffix in (".js", ".mjs")
        }
        result = [
            dict(entry, url=sources[entry["url"]])
            for entry in entries
            if entry["url"] in sources
        ]
        assert any(script["url"].endswith("/app.js") for script in result)
        # Node's test runner merges these V8 ranges with its unit test profiles.
        profile = (
            Path(directory)
            / f"coverage-{os.getpid()}-{time.time_ns() // 1_000_000}-0.json"
        )
        profile.write_text(json.dumps({"result": result}))


if __name__ == "__main__":
    run()
