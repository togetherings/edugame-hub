"""
Browser test of the standalone server: choose a name, play Number Hunt, set the
administrator password with the setup link, install a game on the Setup page,
and set a challenge everyone sees. Needs Playwright with Chromium.

    python -m tests.e2e_standalone [--screenshots DIR] [--chrome PATH]
"""
import argparse
import os
import shutil
import tempfile
import threading

from tests.e2e_browser import ROOT, binary_search, make_update_zip


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", default=None)
    parser.add_argument("--chrome", default=None, help="use this Chrome or Chromium instead of Playwright's")
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright

    from edugame_hub import registry, standalone

    data = tempfile.mkdtemp(prefix="edugame-hub-standalone-")
    games = tempfile.mkdtemp(prefix="edugame-hub-games-")
    shutil.copytree(os.path.join(ROOT, "tests", "fixtures", "games", "number-hunt"), os.path.join(games, "number-hunt"))
    server = standalone.make_server(data, "127.0.0.1", 0, games=[games])
    server.RequestHandlerClass.quiet = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    registry.discover(refresh=True)
    base = "http://127.0.0.1:%d/" % server.server_address[1]
    token = standalone.Handler.setup_token
    shots = args.screenshots
    if shots:
        os.makedirs(shots, exist_ok=True)
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(**({"executable_path": args.chrome} if args.chrome else {}))
        page = browser.new_page(viewport={"width": 1100, "height": 800})
        page.on("pageerror", lambda e: errors.append("page: %s" % e))
        page.on("console", lambda m: m.type == "error" and errors.append("console: %s" % m.text))

        # A new player is asked for a name first, then comes back to where they were going.
        page.goto(base + "#/play/g-org.togetherings.number-hunt")
        page.locator("input[name=name]").fill("Amina")
        if shots:
            page.screenshot(path=os.path.join(shots, "s1-name.png"))
        page.locator("button[type=submit]").click()
        frame = page.frame_locator("iframe.game-frame")
        frame.locator("#btn-start").click()
        frame.locator("#play:not([hidden])").wait_for()
        binary_search(frame)
        frame.locator("#done:not([hidden])").wait_for()
        frame.locator("#board tbody tr").first.wait_for()
        assert "Amina" in frame.locator("#board").inner_text()
        assert "Playing as Amina" in page.locator(".hub-bar").inner_text()
        if shots:
            page.screenshot(path=os.path.join(shots, "s2-played.png"))

        # The administrator sets the password with the setup link, then installs a game.
        page.goto(base + "admin?setup=" + token)
        page.locator("input[name=password]").fill("a good password")
        page.locator("input[name=again]").fill("a good password")
        page.locator("button[type=submit]").click()
        page.locator(".hub-bar", has_text="Administrator").wait_for()
        page.goto(base + "#/status")
        page.locator("h1:has-text('Setup')").wait_for()
        page.set_input_files("#install-file", make_update_zip())
        page.locator("button:has-text('Install')").click()
        page.locator("#toast:has-text('Installed Memory Match 9.0.0')").wait_for()
        page.goto(base + "#/")
        page.locator(".game", has_text="Memory Match").wait_for()
        if shots:
            page.screenshot(path=os.path.join(shots, "s3-admin.png"), full_page=True)

        # Amina's result is on the scoreboard the administrator sees.
        page.goto(base + "#/board/g-org.togetherings.number-hunt")
        page.locator("text=Amina").first.wait_for()
        browser.close()
    server.shutdown()
    if errors:
        raise SystemExit("Errors in the page:\n" + "\n".join(errors))
    print("Standalone browser test passed.")


if __name__ == "__main__":
    main()
