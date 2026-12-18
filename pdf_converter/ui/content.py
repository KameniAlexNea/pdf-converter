import html as html_lib
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from ..config import (
    ALLOW_PUBLIC_API,
    MAX_FILE_SIZE_BYTES,
    MAX_IMAGE_DIMENSION,
    MAX_IMAGE_PIXELS,
    MAX_PDF_PAGES,
    MAX_TOTAL_PAGES,
    MAX_TOTAL_UPLOAD_BYTES,
    MAX_UPLOAD_FILES,
    MAX_OUTPUT_BYTES,
    format_size,
    logger,
)
from ..security import _find_clamav

# ---------------------------------------------------------------------------
# Interface content, styles and layout
# ---------------------------------------------------------------------------


HELP_JS = """
const openBtn = element.querySelector('[data-pc-help-open]');
const dialog = element.querySelector('[data-pc-help-dialog]');
const closeBtn = element.querySelector('[data-pc-help-close]');
if (openBtn && dialog) {
  openBtn.addEventListener('click', () => {
    if (dialog.showModal) { dialog.showModal(); } else { dialog.setAttribute('open', ''); }
  });
}
if (closeBtn && dialog) {
  closeBtn.addEventListener('click', () => {
    if (dialog.close) { dialog.close(); } else { dialog.removeAttribute('open'); }
  });
}
if (dialog) {
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog) {
      if (dialog.close) { dialog.close(); } else { dialog.removeAttribute('open'); }
    }
  });
  dialog.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      if (dialog.close) { dialog.close(); } else { dialog.removeAttribute('open'); }
    }
  });
}
const tabs = element.querySelectorAll('[data-pc-tab]');
tabs.forEach((tab) => {
  tab.addEventListener('click', () => {
    const target = tab.getAttribute('data-pc-tab');
    tabs.forEach((item) => item.classList.toggle('is-active', item === tab));
    element.querySelectorAll('[data-pc-panel]').forEach((panel) => {
      panel.style.display = panel.getAttribute('data-pc-panel') === target ? 'block' : 'none';
    });
  });
});
"""

RESULT_EMPTY_HTML = (
    '<div class="pc-result-empty">Your merged PDF will appear here.<br>'
    "<span>Click <strong>Merge into PDF</strong> once your documents are arranged.</span></div>"
)

PAGE_HINT_HTML = (
    '<div class="pc-hint"><strong>Select pages syntax:</strong> '
    "<code>all</code> (default) · <code>1-3</code> · <code>1,4,6-8</code> · "
    "<code>8-1</code> (reverse) · <code>none</code>. "
    "Click a row to select it, then move it with ↑ / ↓ or drag files in the upload box.</div>"
)

FOOTER_HTML = """
<div class="pc-footer">
  Made by <strong>KameniAlexNea</strong> ·
  <a href="https://github.com/KameniAlexNea/pdf-converter" target="_blank" rel="noopener noreferrer">
    github.com/KameniAlexNea/pdf-converter
  </a>
</div>
"""

APP_CSS = """
body {
  background-color: var(--background-fill-secondary);
  background-image:
    radial-gradient(900px 420px at 6% -6%, rgba(99, 102, 241, 0.18), transparent 62%),
    radial-gradient(820px 420px at 98% -4%, rgba(14, 165, 233, 0.15), transparent 60%);
  background-attachment: fixed;
}

.gradio-container {
  max-width: 1240px !important;
  margin: 0 auto !important;
  padding: 22px 18px 30px !important;
  background: transparent !important;
}

.pc-hero {
  position: relative;
  overflow: hidden;
  border-radius: 22px;
  padding: 30px 34px 28px;
  color: #fff;
  background:
    radial-gradient(520px 220px at 92% 10%, rgba(255, 255, 255, 0.18), transparent 70%),
    linear-gradient(128deg, #4338ca 0%, #6d28d9 48%, #0284c7 100%);
  box-shadow: 0 24px 48px -26px rgba(67, 56, 202, 0.75);
  margin-bottom: 18px;
}
.pc-hero h1 {
  margin: 6px 0 8px !important;
  font-size: 2.05rem !important;
  line-height: 1.15 !important;
  font-weight: 800 !important;
  letter-spacing: -0.02em;
  color: #fff !important;
}
.pc-hero-kicker {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.78rem;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  opacity: 0.9;
}
.pc-hero-sub {
  margin: 0;
  max-width: 640px;
  font-size: 0.98rem;
  line-height: 1.55;
  color: rgba(255, 255, 255, 0.92) !important;
}
.pc-hero-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 16px;
}
.pc-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 12px;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 600;
  background: rgba(255, 255, 255, 0.16);
  border: 1px solid rgba(255, 255, 255, 0.28);
  backdrop-filter: blur(4px);
}

.pc-layout { align-items: flex-start; gap: 28px !important; }
.pc-col { gap: 26px !important; }

/* Sections sit directly on the page — no outer card border or background */
.pc-card {
  background: transparent !important;
  border: none !important;
  border-radius: 0 !important;
  box-shadow: none !important;
  padding: 0 !important;
  gap: 10px !important;
}
.pc-card .styler {
  background: transparent !important;
}

.pc-step {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin: 0 0 2px;
}
.pc-step-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 9px;
  background: linear-gradient(135deg, #4f46e5, #7c3aed);
  color: #fff;
  font-size: 0.8rem;
  font-weight: 800;
  box-shadow: 0 6px 14px -6px rgba(79, 70, 229, 0.65);
  flex: none;
}
.pc-step-title { font-size: 1.02rem; font-weight: 700; color: var(--body-text-color); }
.pc-step-sub { font-size: 0.84rem; color: var(--body-text-color-subdued); }

.pc-upload {
  border: 2px dashed rgba(99, 102, 241, 0.45) !important;
  border-radius: 14px !important;
  background: var(--background-fill-secondary) !important;
}
.pc-upload:hover { border-color: rgba(99, 102, 241, 0.85) !important; }

.pc-table { border-radius: 14px !important; overflow: hidden; }
.pc-toolbar { gap: 8px !important; }
.pc-toolbar button { flex: 1 1 0; min-width: 110px; }

.pc-hint {
  font-size: 0.82rem;
  color: var(--body-text-color-subdued);
  line-height: 1.5;
}
.pc-hint code {
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--background-fill-secondary);
  border: 1px solid var(--border-color-primary);
  font-size: 0.78rem;
}

.pc-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 8px 12px;
  border-radius: 11px;
  background: var(--background-fill-secondary);
  border: 1px solid var(--border-color-primary);
  font-size: 0.86rem;
  color: var(--body-text-color-subdued);
  line-height: 1.45;
}
.pc-status strong { color: var(--body-text-color); }

.pc-warning {
  margin-top: 8px;
  padding: 10px 12px;
  border-radius: 11px;
  background: rgba(245, 158, 11, 0.12);
  border: 1px solid rgba(245, 158, 11, 0.4);
  color: #b45309;
  font-size: 0.84rem;
}
.dark .pc-warning { color: #fcd34d; }
.pc-warning ul { margin: 6px 0 0; padding-left: 18px; }

.pc-note {
  padding: 8px 12px;
  border-radius: 10px;
  font-size: 0.84rem;
  color: var(--body-text-color-subdued);
  background: var(--background-fill-secondary);
  border: 1px solid var(--border-color-primary);
  line-height: 1.45;
}
.pc-note-warn {
  background: rgba(245, 158, 11, 0.12);
  border-color: rgba(245, 158, 11, 0.4);
  color: #b45309;
}
.dark .pc-note-warn { color: #fcd34d; }
.pc-note-ok {
  background: rgba(16, 185, 129, 0.12);
  border-color: rgba(16, 185, 129, 0.4);
  color: #047857;
}
.dark .pc-note-ok { color: #6ee7b7; }

.pc-actions { gap: 10px !important; }
.pc-merge-btn {
  flex: 2 1 0;
  background: linear-gradient(135deg, #4f46e5, #7c3aed) !important;
  border: none !important;
  color: #fff !important;
  font-weight: 700 !important;
  box-shadow: 0 14px 26px -14px rgba(79, 70, 229, 0.7) !important;
}
.pc-merge-btn:hover { filter: brightness(1.07); }

.pc-result-file { border-radius: 14px !important; }
.pc-result-empty {
  padding: 18px 16px;
  border-radius: 14px;
  border: 2px dashed var(--border-color-primary);
  text-align: center;
  color: var(--body-text-color-subdued);
  font-size: 0.9rem;
  line-height: 1.55;
}
.pc-result-empty span { font-size: 0.82rem; opacity: 0.85; }

.pc-success {
  padding: 14px 16px;
  border-radius: 14px;
  background: rgba(16, 185, 129, 0.12);
  border: 1px solid rgba(16, 185, 129, 0.4);
}
.pc-success-title { font-weight: 800; color: #047857; margin-bottom: 4px; }
.dark .pc-success-title { color: #6ee7b7; }
.pc-success-body { font-size: 0.88rem; color: var(--body-text-color); line-height: 1.5; }

.pc-help-trigger {
  position: absolute;
  top: 20px;
  right: 22px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 14px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.35);
  background: rgba(255, 255, 255, 0.14);
  color: #fff;
  font-size: 0.82rem;
  font-weight: 600;
  cursor: pointer;
  backdrop-filter: blur(4px);
  transition: background 0.15s ease, border-color 0.15s ease;
}
.pc-help-trigger:hover {
  background: rgba(255, 255, 255, 0.24);
  border-color: rgba(255, 255, 255, 0.55);
}
.pc-help-dialog {
  width: min(640px, calc(100vw - 32px));
  max-height: min(78vh, 720px);
  padding: 0;
  border: 1px solid var(--border-color-primary);
  border-radius: 18px;
  background: var(--background-fill-primary);
  color: var(--body-text-color);
  box-shadow: 0 40px 80px -30px rgba(2, 6, 23, 0.65);
  overflow: hidden;
}
.pc-help-dialog::backdrop {
  background: rgba(2, 6, 23, 0.62);
  backdrop-filter: blur(3px);
}
.pc-help-dialog[open] {
  display: flex;
  flex-direction: column;
}
.pc-help-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 20px 12px;
}
.pc-help-title {
  font-size: 1.08rem;
  font-weight: 800;
  color: var(--body-text-color);
}
.pc-help-sub {
  font-size: 0.82rem;
  color: var(--body-text-color-subdued);
  margin-top: 2px;
}
.pc-help-close {
  border: none;
  background: var(--background-fill-secondary);
  color: var(--body-text-color);
  width: 30px;
  height: 30px;
  border-radius: 9px;
  cursor: pointer;
  font-size: 0.85rem;
}
.pc-help-close:hover { filter: brightness(1.1); }
.pc-help-tabs {
  display: flex;
  gap: 6px;
  padding: 0 20px 10px;
  border-bottom: 1px solid var(--border-color-primary);
}
.pc-help-tab {
  border: none;
  background: transparent;
  color: var(--body-text-color-subdued);
  font-size: 0.86rem;
  font-weight: 600;
  padding: 7px 12px;
  border-radius: 10px;
  cursor: pointer;
}
.pc-help-tab:hover {
  background: var(--background-fill-secondary);
  color: var(--body-text-color);
}
.pc-help-tab.is-active {
  background: rgba(99, 102, 241, 0.16);
  color: var(--body-text-color);
}
.pc-help-panel {
  padding: 14px 20px 20px;
  overflow-y: auto;
  font-size: 0.88rem;
  line-height: 1.65;
  color: var(--body-text-color-subdued);
}
.pc-info-list {
  margin: 4px 0 0;
  padding-left: 18px;
  font-size: 0.86rem;
  line-height: 1.65;
  color: var(--body-text-color-subdued);
}
.pc-info-list strong { color: var(--body-text-color); }
.pc-info-title {
  font-size: 0.88rem;
  font-weight: 700;
  color: var(--body-text-color);
  margin: 10px 0 2px;
}
.pc-info-list code {
  padding: 1px 5px;
  border-radius: 6px;
  background: var(--background-fill-secondary);
  border: 1px solid var(--border-color-primary);
  font-size: 0.78rem;
}

.pc-footer {
  margin-top: 22px;
  text-align: center;
  font-size: 0.82rem;
  color: var(--body-text-color-subdued);
  line-height: 1.6;
}
.pc-footer a { color: var(--link-text-color); text-decoration: none; }
.pc-footer a:hover { text-decoration: underline; }

@media (max-width: 760px) {
  .pc-hero { padding: 22px 20px; }
  .pc-hero h1 { font-size: 1.65rem !important; }
  .gradio-container { padding: 12px 10px 24px !important; }
}

@media (max-width: 560px) {
  .pc-help-trigger { position: static; margin-bottom: 10px; }
}
"""


def _build_app_icon() -> Path | None:
    """Generate the app favicon at runtime so it works in the single-file container."""
    try:
        icon_dir = Path(tempfile.gettempdir()) / "pdf-converter-assets"
        icon_dir.mkdir(parents=True, exist_ok=True)
        icon_path = icon_dir / "favicon.png"
        if icon_path.exists():
            return icon_path

        size = 256
        grad_size = 64
        gradient = Image.new("RGB", (grad_size, grad_size))
        pixels = gradient.load()
        colors = ((67, 56, 202), (109, 40, 217), (2, 132, 199))
        for y in range(grad_size):
            for x in range(grad_size):
                t = (x + y) / (2 * (grad_size - 1))
                if t < 0.5:
                    u = t / 0.5
                    start, end = colors[0], colors[1]
                else:
                    u = (t - 0.5) / 0.5
                    start, end = colors[1], colors[2]
                pixels[x, y] = tuple(int(start[i] + (end[i] - start[i]) * u) for i in range(3))
        gradient = gradient.resize((size, size), Image.Resampling.BICUBIC)

        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle((8, 8, size - 8, size - 8), radius=56, fill=255)
        canvas.paste(gradient, (0, 0), mask)

        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((98, 46, 190, 194), radius=14, fill=(224, 231, 255, 235))
        draw.rounded_rectangle((68, 64, 160, 212), radius=14, fill=(255, 255, 255, 255))
        draw.polygon([(134, 64), (160, 64), (160, 90)], fill=(199, 210, 254, 255))
        draw.rounded_rectangle((86, 116, 142, 126), radius=5, fill=(79, 70, 229, 255))
        draw.rounded_rectangle((86, 140, 142, 150), radius=5, fill=(124, 58, 237, 255))
        draw.rounded_rectangle((86, 164, 124, 174), radius=5, fill=(14, 165, 233, 255))
        canvas.save(icon_path, format="PNG")
        return icon_path
    except Exception as exc:
        logger.warning("Could not generate favicon: %s", exc)
        return None


def _hero_html() -> str:
    return f"""
<div class="pc-hero">
  <button type="button" class="pc-help-trigger" data-pc-help-open>📖 Help &amp; security</button>
  <div class="pc-hero-kicker">🌐 Online PDF toolkit</div>
  <h1>PDF Converter</h1>
  <p class="pc-hero-sub">
    Combine images and PDFs into a single document. Reorder files, pick exactly which
    pages to include from each document, and download one clean PDF.
  </p>
  <div class="pc-hero-badges">
    <span class="pc-badge">🔒 Processed on this server</span>
    <span class="pc-badge">🔀 Reorder documents</span>
    <span class="pc-badge">📑 Select pages per document</span>
  </div>
</div>
<dialog class="pc-help-dialog" data-pc-help-dialog aria-label="Help and security information">
  <div class="pc-help-head">
    <div>
      <div class="pc-help-title">Help &amp; security</div>
      <div class="pc-help-sub">Page selection syntax, limits and protections</div>
    </div>
    <button type="button" class="pc-help-close" data-pc-help-close aria-label="Close">✕</button>
  </div>
  <div class="pc-help-tabs" role="tablist">
    <button type="button" class="pc-help-tab is-active" data-pc-tab="examples">Page selection</button>
    <button type="button" class="pc-help-tab" data-pc-tab="security">Privacy &amp; security</button>
  </div>
  <div class="pc-help-panel" data-pc-panel="examples">{_page_examples_html()}</div>
  <div class="pc-help-panel" data-pc-panel="security" style="display:none">{_security_html()}</div>
</dialog>
"""


def _step_html(number: int, title: str, subtitle: str = "") -> str:
    sub = f'<span class="pc-step-sub">{html_lib.escape(subtitle)}</span>' if subtitle else ""
    return (
        f'<div class="pc-step"><span class="pc-step-num">{number}</span>'
        f'<span class="pc-step-title">{html_lib.escape(title)}</span>{sub}</div>'
    )


def _page_examples_html() -> str:
    return (
        '<div class="pc-info-title">Per-document page selection</div>'
        '<ul class="pc-info-list">'
        "<li><code>all</code> — include every page (default)</li>"
        "<li><code>1-3</code> — pages 1 through 3</li>"
        "<li><code>1,4,6-8</code> — mix single pages and ranges, in that order</li>"
        "<li><code>8-1</code> — ranges work backwards to reverse pages</li>"
        "<li><code>none</code> — skip the document (or untick <strong>Include</strong>)</li>"
        "</ul>"
        '<div class="pc-info-title">How ordering works</div>'
        '<ul class="pc-info-list">'
        "<li>Drag files in the upload box, or select a table row and use "
        "<strong>↑ Move up</strong> / <strong>↓ Move down</strong>.</li>"
        "<li>Documents merge from top to bottom; selected pages keep the order you list them.</li>"
        "</ul>"
    )


def _security_html() -> str:
    scanner = _find_clamav()
    if scanner:
        malware_line = (
            f"<strong>Malware scanning:</strong> ClamAV detected "
            f"(<code>{html_lib.escape(Path(scanner).name)}</code>) — uploads are scanned before processing."
        )
    else:
        malware_line = (
            "<strong>Malware scanning:</strong> ClamAV is not installed on this host, so files are "
            "validated structurally and parsed with safe readers only (uploaded content is never executed)."
        )
    api_state = "enabled" if ALLOW_PUBLIC_API else "disabled"
    return (
        '<div class="pc-info-title">Protections in place</div>'
        '<ul class="pc-info-list">'
        "<li>File types are verified by <strong>content signature</strong>, not just the extension.</li>"
        "<li>Uploads are confined to an isolated temp folder, use sanitized names, and are purged automatically.</li>"
        "<li>Images are guarded against <strong>decompression bombs</strong>; corrupt files are rejected.</li>"
        "<li>Password-protected PDFs are rejected and PDF parsing errors are handled safely.</li>"
        f"<li>{malware_line}</li>"
        f"<li>Server-side error details are hidden from the browser; the programmatic API is {api_state}.</li>"
        "</ul>"
        '<div class="pc-info-title">Current limits</div>'
        '<ul class="pc-info-list">'
        f"<li>Maximum <strong>{MAX_UPLOAD_FILES}</strong> files per merge</li>"
        f"<li>Maximum <strong>{format_size(MAX_FILE_SIZE_BYTES)}</strong> per file and "
        f"<strong>{format_size(MAX_TOTAL_UPLOAD_BYTES)}</strong> total</li>"
        f"<li>Maximum <strong>{MAX_PDF_PAGES}</strong> pages per PDF and "
        f"<strong>{MAX_TOTAL_PAGES}</strong> merged pages</li>"
        f"<li>Images up to <strong>{MAX_IMAGE_PIXELS:,}</strong> pixels and "
        f"<strong>{MAX_IMAGE_DIMENSION:,} px</strong> per side</li>"
        f"<li>Output PDF capped at <strong>{format_size(MAX_OUTPUT_BYTES)}</strong></li>"
        "</ul>"
    )
