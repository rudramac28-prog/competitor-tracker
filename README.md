# Competitor tracker

Checks your competitors' pages every day and keeps a log of what changed: prices, headlines and page titles, with the old and new text side by side.

It is one Python file with no packages to install, and it runs free on GitHub Actions.

## Use it

Edit `competitors.json`, then run:

```
python tracker.py
```

Open `site/index.html` to read the result. The first run saves a starting point, and changes appear from the second run on.

## Put it online

1. Push this folder to a public GitHub repo. GitHub Pages needs a paid plan for private repos.
2. In the repo, open Settings, then Pages, and set the source to "GitHub Actions".
3. Open the Actions tab and run the workflow once.

## Good to know

- It follows each site's `robots.txt` and reads each page once a day.
- It saves titles, headlines and price lines. The rest of the page is kept only as short fingerprints, not as a copy.
- If a page comes back mostly empty, such as a "checking your browser" screen, that reading is ignored and the page says so.
- Prices that a site loads with JavaScript are not seen. Apollo's pricing page is one example.
- The companies in `competitors.json` are examples. In a public repo, everyone can see who you watch.

Run the tests with `python -m unittest`.
