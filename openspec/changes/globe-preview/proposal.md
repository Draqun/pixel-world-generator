# Proposal

## Why

The overview of a spherical world is an equirectangular map. It stretches the polar areas over the
whole width of the picture, so a polar continent looks like a long coast. Seen as a globe, shapes and
neighbours are right.

This is a proposal the owner may reject. Without any code, `biome-preview.png` can already be wrapped
around a sphere in a 3D tool.

## What Changes

- Add `world-globe`: draw a saved overview of a spherical world as `globe.png`, four views of a
  globe: front, back, north pole and south pole.
- Read the saved overview files; generate nothing again.
- In a second, optional slice, add `--html`: one self-contained `globe.html` that a browser turns
  with the mouse, without server, library or network.
- Change no existing file, export or command.

## Capabilities

### New Capabilities

- `globe-preview`: a saved spherical overview seen as a globe.

### Modified Capabilities

None.

## Impact

One small pure module, a writer function, one command, one make target, guide text and tests. No new
dependency. The second slice adds about 100 lines of HTML, JavaScript and a shader, and needs the
owner's decision on the rule that output is data, never game code.

Out of scope: flat and wrapped worlds, raised 3D relief, sun light and night side, labels, grid
lines, animation, regions on the globe, a larger overview than a world can have today.
