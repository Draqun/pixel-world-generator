# Design

## Context

A spherical overview has `n` rows and `2n` columns, 1024 by 512 by default, equirectangular. Its
variants are `overview/` (heightmap only), `overview-major/` (`water-preview.png`) and
`overview-biomes-<season>/` (`biome-preview.png`). `png.py` reads and writes our PNGs.

A throwaway prototype drew the spring biome overviews of Earth 42 and Earth 7 as globes, and a viewer
for Earth 42.

## Goals / Non-Goals

**Goals:** see the shapes of a spherical world without polar stretching; deterministic files; little
code.

**Non-Goals:** a map viewer, zoom to region detail, a 3D terrain model. On a 6371 km sphere the 400 m
height range is far below one pixel.

## Decisions

### A new command

`world-globe --project P [--biomes [--season S] | --water major] [--lon 0] [--lat 0] [--html]`, with
`make world-globe`. The flags name the source overview as `world-overview` named it; without them the
terrain overview is drawn in the grey of its height. A missing source is an error that names the
`world-overview` command to run. `world-overview` itself is not extended: it generates, this only
draws.

The source file must match the hash in `coverage.json`.

Flat and wrapped worlds are rejected before anything is written.

### The picture

Orthographic, two by two: the view centred on (`lon`, `lat`), the view from the opposite point, then
the north and the south pole. Samples are read bilinearly, wrapped in longitude; past a pole they
continue on the other side. Two by two samples per pixel smooth the rim. The background is dark.

### Size

One source pixel covers one output pixel at the centre when the diameter is `columns / pi` (326 for
1024). The diameter is `round(2 * columns / pi)`, 652, and the picture 1304 by 1304. In the prototype
this looked sharp enough; at 1024 rivers became stairs and coasts soft. There is no size option.

A sharper source exists only as another world: `overview_resolution` is part of the world definition,
and 724 (1448 by 724) is the most its 1,048,576 sample budget allows. Terrain is conditioned to the
overview samples, so such a world is not the same one.

### Light

The previews keep their relief shading, lit from the north-west of the map. On a globe this direction
turns around the poles; with today's gentle relief the prototype pictures, also enlarged at the south
pole, showed nothing wrong. The globe adds only a darker rim, `1 - 0.35 * (1 - z)`, with `z` the
cosine of the angle from the centre of the view. Without it the disc looked flat. There is no sun: it
would darken half of each view.

### Publication

`globes/globe-<sha256 of metadata>/` with `globe.png`, `metadata.json`, `README.md` and, with
`--html`, `globe.html`. It is indexed in `coverage.json` and never replaced, like every export.
Metadata records world ID, seed, generator version, the source area, file and hash, the projection,
the four view centres, the diameter, the rim darkening, the sampling rule and whether a viewer was
written.

The same source and parameters give the same bytes, on the same platform, as for every export.

### The viewer (second slice)

One HTML file: the source preview embedded as a data URI, one WebGL 2 fragment shader with the same
sphere and rim formulas, drag, wheel, arrow keys and plus or minus. A content security policy of
`default-src 'none'` (inline script and style, data images) keeps it from loading anything. It holds
no time, path or random value, so it is a fixed template plus the image. It starts on (`lon`, `lat`).
Without WebGL 2 it says so. It shows the same pixels as `globe.png` does, not more detail: zooming
only enlarges.

It is offered only with `--html`, because AGENTS.md says that output is data, never game code. A
viewer is not game code and nothing reads it back, but it is a program in the output. The owner
decides; if yes, AGENTS.md gets one sentence that allows a self-contained viewer as presentation.

## Measured with the prototype

- Four views of a 1024 by 512 source: about 2 s CPU, 0.3 GB peak, 1.1 MB PNG. The overview itself
  took 34 to 37 s CPU.
- Viewer of Earth 42: 307 kB. Headless Chrome 159, software rendering: no console message, no request
  beyond the file, drag, wheel and arrow keys change the view, about 24 ms per frame at 652 pixels.
  Its first frame differs from the numpy picture of the same view by 0.3 of 255 on average, by more
  than 8 in 1.4% of pixels.

## Risks / Trade-offs

- [The viewer is checked by hand] pytest can check its bytes, its policy and its embedded image, not
  what a browser draws. A headless browser test would be a new dependency.
- [Blur when enlarged] The source has about 39 km per pixel at the equator of an Earth-sized world.
- [Coarse worlds] A small `overview_resolution` gives a small picture.

## Migration Plan

Additive. It publishes new areas only.

## Rejected Alternatives

- A flag on `world-overview`: it would generate the overview again or behave as two commands.
- A second flat projection: an equal-area map still bends shapes at the poles.
- A 3D library (three.js, CesiumJS): a dependency and a download for one shader.
- A mesh file with the texture: needs a 3D program to look at, and the preview already serves that.
- A turning animation: we write PNG only.
