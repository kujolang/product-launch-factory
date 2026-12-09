# Documentation check performance

The Markdown link checker prunes `.runtime`, `node_modules` and `.git` before walking the repository. It checks the same visible files and local links.

On Intel macOS with Python 3.10, nine alternating runs with 2,000 synthetic entries in the excluded directories took a median of 320.35 ms before and 103.74 ms after. The validator produced identical output on valid docs and still rejected a broken link in a visible file.
