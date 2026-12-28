"""Every selector the publish step uses, in one file.

The mock values match tools/mock_admin.py. The `live` block is the shape the
real Next.js admin is expected to have; it is unverified until the deploy run
with him present, and it is the only thing that should need to change when we
point the adapter at the real site.
"""

from __future__ import annotations

SELECTORS: dict[str, dict[str, str]] = {
    "mock": {
        "new_post_path": "/posts/new",
        "new_post_link": '[data-testid="new-post"]',
        "login_marker": 'body[data-app="mock-admin"]',
        "title": '[data-testid="title-field"]',
        "body": '[data-testid="body-editor"]',
        "category": '[data-testid="category-select"]',
        "tags": '[data-testid="tags-field"]',
        "image_input": '[data-testid="image-input"]',
        "publish_button": '[data-testid="publish-button"]',
        "notice": '[data-testid="notice"]',
        "success_marker": '[data-testid="post-title"]',
        "public_title": '[data-testid="post-title"]',
        "public_body": '[data-testid="post-body"]',
        "public_image": '[data-testid="featured-image"]',
        "public_category": '[data-testid="post-category"]',
    },
    "live": {
        # Unverified until the deploy run. Filled from the real editor then.
        "new_post_path": "/posts/new",
        "new_post_link": 'a[href$="/posts/new"]',
        "login_marker": '[data-testid="editor"], [contenteditable="true"]',
        "title": 'input[name="title"], [data-testid="title-field"]',
        "body": '[contenteditable="true"]',
        "category": 'select[name="category"], [data-testid="category-select"]',
        "tags": 'input[name="tags"]',
        "image_input": 'input[type="file"]',
        "publish_button": 'button:has-text("Publish")',
        "notice": '[role="alert"], .toast, [data-testid="notice"]',
        "success_marker": 'text=Published',
        "public_title": "h1",
        "public_body": "article",
        "public_image": "article img",
        "public_category": "article a[rel='category']",
    },
}


def for_mode(mode: str) -> dict[str, str]:
    return SELECTORS.get(mode, SELECTORS["mock"])
