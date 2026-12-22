Add `world-overview --water none|major`: hydrology-enabled worlds can export a generalised
major-water overview to `overview-major/` (water.png, water.json, water-preview.png) with the same
heightmap bytes as the terrain-only overview, which is unchanged. Overview publication is now
staged and rolls back on interruption. Published region and overview directories now take the
project directory's permission bits, including setgid; regions were owner-only (0700) before. Regional water is not exported yet.
