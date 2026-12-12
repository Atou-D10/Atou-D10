# Visual sources

HTML/SVG sources of the profile banner and project covers.

Regenerate a PNG with a Chromium-based browser in headless mode, then downscale to the final size
(1200×400 for the banner, 800×400 for the covers):

```bash
msedge --headless=new --hide-scrollbars --force-device-scale-factor=2 \
  --window-size=1200,400 --virtual-time-budget=10000 \
  --screenshot=banner@2x.png file:///path/to/banner.html

# covers: same command with --window-size=800,400 and
# cover.html#traffic | #churn | #agent | #rag
```
