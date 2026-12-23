# Tasks

Prerequisite: biome-generation is merged. Each numbered section is one PR; open it before the next.
For every section include tests and docs, run make check, add a changelog fragment and update both
roadmaps. Show the listed files to the owner.

## 1. Globe picture

Owner sees: `globe.png` of Earth 42 and Earth 7 with biomes.

- [x] 1.1 Add the pure orthographic drawing; verify the centre and pole samples against the source, the longitude wrap, continuity across a pole and repeat bytes.
- [x] 1.2 Add `world-globe` and `make world-globe` for the three overview kinds with metadata and guide; verify a missing or altered source, rejection of flat and wrapped worlds before any write, no changed existing file, and report time and memory.

## 2. Viewer (only if the owner allows HTML output)

Owner sees: `globe.html` of Earth 42, turned with the mouse.

- [ ] 2.1 Add `--html` with the self-contained viewer and its policy, and allow it in AGENTS.md; verify repeat bytes, the embedded image, no external address, and check drawing, mouse and keys in a browser by hand.

## Workflow follow-up

- After the final PR and owner visual confirmation, synchronize globe-preview and archive.
