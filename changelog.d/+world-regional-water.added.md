Add `region-export --water auto|none|detailed`: regions of hydrology-enabled worlds now export
one-metre `water.png`, connected-feature `water.json` and `water-preview.png` by default
(`auto`); terrain bytes are the same with and without them, and `write_region` takes the same
`water` values. Regional `water.json` positions are displaced world positions, river bank outlines
included, within 1 m of `water.png`; the preview shades each region by its own relief. Add `make water-world-reference` for reference overviews and crops.
