# Walking access at city scale: the networkx and pandana blocks

Measured on 2026-12-31 for the walking-access reference
(`skills/open-map-stack/references/walking-access.md`), whose "city scale" had
no number (#338 review, item 6). The skill text says what to watch and when to
switch; the numbers are kept here, because they depend on the host and the
versions.

## Method

- **Host.** One shared Linux x86_64 virtual machine: AMD EPYC-Genoa, 8 vCPUs,
  15.2 GiB RAM. Other jobs ran on it throughout; the 1-minute load average was
  17-39 during the runs. CPU seconds (user + system, all threads, from
  `getrusage`) are therefore the main measure; wall seconds are given too.
- **Versions.** Python 3.12.14, networkx 3.7, pandana 0.8.1, pandas 3.0.6,
  NumPy 2.5.4, SciPy 1.18.1 (only to build the network). OSMnx is not involved:
  the network is built directly as the graph OSMnx would return.
- **Network.** Synthetic, not real OSM data. The Voronoi ridges of `seeds`
  random points (NumPy seed 0) in a square sized so that blocks are about 100 m
  across. Each ridge is a street with shape nodes at random places, one per
  20 m on average, as an unsimplified OSM street has; junctions have degree 3.
  Every edge is walkable both ways, as after
  `graph_from_xml(bidirectional=True)`, and `travel_time` is the length at
  4 km/h. 1,200 seeds give 10,190 nodes and 22,506 edges; 4,800 seeds give 42,633
  nodes and 94,342 edges; each is one component.
- **Points.** 5,000 or 50,000 origins and 300 or 1,000 destinations on random
  nodes (Python `random` seed 1), each with a random snap distance of 0-50 m.
  50,000 is about one point per building in a city.
- **Code.** The shipped blocks, read from walking-access.md and run with
  `exec`. The networkx block is the one under "Reachable destinations and
  coverage"; the pandana block is the one under "Many origins with pandana". Each
  router ran in its own process with `OMP_NUM_THREADS=1`, at a 15-minute limit
  unless stated otherwise.

The generator, as run:

```python
def voronoi_city(seeds, seed=0, spacing_m=20.0):
    rng = np.random.default_rng(seed)
    side = 100.0 * math.sqrt(seeds)
    vor = scipy.spatial.Voronoi(rng.uniform(0, side, size=(seeds, 2)))
    inside = [(0 <= x <= side and 0 <= y <= side) for x, y in vor.vertices]
    G = nx.MultiDiGraph()
    for k, (x, y) in enumerate(vor.vertices):
        if inside[k]:
            G.add_node(k, x=500000 + x, y=6470000 + y)
    next_id = len(vor.vertices)
    for a, b in vor.ridge_vertices:
        if a < 0 or b < 0 or not (inside[a] and inside[b]):
            continue
        (x0, y0), (x1, y1) = vor.vertices[a], vor.vertices[b]
        pieces = max(1, round(math.dist((x0, y0), (x1, y1)) / spacing_m))
        chain = [a]
        for f in sorted(rng.uniform(0, 1, size=pieces - 1)):
            G.add_node(next_id, x=500000 + x0 + f * (x1 - x0), y=6470000 + y0 + f * (y1 - y0))
            chain.append(next_id)
            next_id += 1
        chain.append(b)
        for p, q in zip(chain, chain[1:]):
            length = math.dist((G.nodes[p]["x"], G.nodes[p]["y"]), (G.nodes[q]["x"], G.nodes[q]["y"]))
            for u, v in ((p, q), (q, p)):
                G.add_edge(u, v, length=length, travel_time=length / (4 / 3.6))
    G.remove_nodes_from(list(nx.isolates(G)))
    return G
```

## Results

Memory is the process's resident set: before the block, which holds the
network and the points, and its peak.

### 5,000 origins (the blocks as first measured, before round 2)

| Nodes | Destinations | Limit | networkx CPU s (wall) | networkx memory MB | pandana CPU s (wall) | pandana memory MB |
|---|---|---|---|---|---|---|
| 10,190 | 300 | 15 min | 10.2 (39.8) | 152 to 272 | 1.8 (8.5; 2.5 in a rerun) | 152 to 319 |
| 10,190 | 1,000 | 15 min | 33.6 (65.5) | 156 to 751 | 3.4 (7.9) | 152 to 565 |
| 42,633 | 300 | 15 min | 37.7 (82.9) | 215 to 980 | 5.8 (13.1) | 215 to 694 |
| 10,190 | 300 | 2 min | 9.7 (18.5) | 153 to 332 | 9.7 (20.4) | 153 to 353 |

### 50,000 origins (the blocks at e39bb8c)

Added after the round-2 reviews of #338 found the origin count unmeasured. The
blocks had changed only in the pandana check, which now recomputes five
destinations on pandana's cut edge times. 10,190 nodes and 300 destinations;
the 5,000-origin row at 2 minutes was rerun beside them. Load average 13-23.

| Origins | Limit | networkx CPU s (wall) | networkx memory MB | pandana CPU s (wall) | pandana memory MB | Origins covered |
|---|---|---|---|---|---|---|
| 50,000 | 15 min | 25.6 (66.9) | 159 to 344 | 4.5 (11.2) | 169 to 825 | 50,000 |
| 50,000 | 2 min | 25.4 (70.4) | 163 to 349 | 89.2 (190.1) | 158 to 1,617 | 16,829 |
| 5,000 | 2 min | 9.9 (32.5) | 152 to 332 | 9.8 (27.2) | 152 to 354 | 1,831 |

The round-2 reviewers measured the same within a few per cent: networkx 25.3 s
at 50,000 origins and 15 minutes, pandana 5.0 s and 813 MB there, and pandana
89.2 s and 1,615 MB against networkx 27.4 s and 340 MB at 2 minutes. One
reviewer timed the networkx block's loop over origins and destinations alone:
1.1 CPU s for 5,000 origins and 10.9 s for 50,000, with 300 destinations.

### What the numbers say

- **networkx.** Time and memory follow destinations times nodes, as the
  block keeps one time per node for each destination: about 40-60 bytes for
  each of those entries. Its Python loop adds time that follows origins
  times destinations, about 1 µs a pair here: at 50,000 origins the loop
  was more than half of the run. Memory hardly grew with the origins.
- **pandana.** When every origin reached a destination within the limit, the
  block was about 5-10 times cheaper in CPU than networkx, at both origin
  counts. Its memory grew with origins times destinations too: 319 MB at
  5,000 origins and 825 MB at 50,000. At a 2-minute limit about two thirds of
  the origins reached nothing within it (3,169 of 5,000; 33,171 of 50,000).
  The block then computes their exact times pair by pair with
  `shortest_path_lengths`, about 8.5 µs a pair: at 5,000 origins it cost as
  much as networkx, at 50,000 it took 3.5 times the CPU and 4.6 times the
  memory. The cost of those pairs grows with the lost origins times the
  destinations, so the share of origins that reach nothing within the limit
  decides which block is cheaper.
- **Agreement.** Every run gave the same statuses and covered counts from both
  blocks, and the pandana block's check against networkx passed. The counts of
  origin-destination pairs within the limit differed by 11 of 1.5 million, 38 of
  5 million and 4 of 1.5 million, and at 50,000 origins by 100 of 15 million at
  15 minutes and by none at 2 minutes. Those are walks that end just past 900 s:
  pandana cuts every edge's time down to a whole millisecond, so its times run
  short. Its best times were lower by at most 0.007 s per origin on average.

## pandana's threads on a shared host

The same pandana block, on the same 10,190-node network with 300 destinations,
took 31.2 CPU s (31.3 s wall) with pandana's default of 8 threads, against
1.8 CPU s (2.5 s wall) with `OMP_NUM_THREADS=1`, at a load average of 17-20.
Rerun on the blocks at e39bb8c: 31.3 CPU s (57.8 s wall) with 8 threads against
1.8 CPU s (6.1 s wall) with one, at a load average of 21-27.
Earlier runs with 8 threads at a load average of about 35 spent from 5.8 s to
159 s in `pandana.Network`, which builds the contraction hierarchy, on synthetic
grids and Voronoi networks of 9,232 to 42,633 nodes, and 28 s or more in most of
them. This was seen on one busy host only and was not measured on an
idle one.

## Limits of this measurement

- Synthetic networks only; no real city extract was run. A real city's walk
  network may change every figure here: its junctions have varied degrees, not
  three each; its shape nodes follow the street's geometry, dense on curves
  and sparse on straight streets, not at random along straight ridges; and it
  falls into many components, not one, so more origins can reach nothing within
  the limit, which makes the pandana block dearer (see "What the numbers say").
- One host, shared with other work; repeated runs varied in wall time.
- The pandana block's cost beyond the limit was measured at two origin
  counts on one network; where between them pandana stops paying off depends
  on the share of lost origins, and was not searched for.
- networkx at 42,633 nodes with 1,000 destinations was not run: by the measured
  rate it needs about 2.3 GB more memory, more than the host had free.
