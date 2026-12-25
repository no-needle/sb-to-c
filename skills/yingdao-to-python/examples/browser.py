"""Offline browser example. Install playwright and chromium first."""
from playwright.sync_api import sync_playwright, expect


def lookup(page, keyword):
    page.get_by_label("关键词").fill(keyword)
    page.get_by_role("button", name="查询").click()
    result = page.locator("output")
    expect(result).to_have_text(keyword)
    return result.inner_text()


def main(channel=None):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel)
        try:
            page = browser.new_page()
            page.set_content("""<label>关键词<input></label>
            <button onclick="document.querySelector('output').value=document.querySelector('input').value">查询</button>
            <output></output>""")
            return lookup(page, "示例")
        finally:
            browser.close()


if __name__ == "__main__":
    print(main())
