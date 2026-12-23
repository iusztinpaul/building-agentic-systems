"""The **Graph renderer**, which draws a payload as an interactive HTML page.

The page loads its libraries from a CDN. Without a network connection it shows
an empty canvas.

Every view uses this renderer. Do not add a second renderer or layout engine.
"""

import json
import logging
import re
import webbrowser
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from tree.config.app_config import app_config
from tree.config.paths import GRAPHS_DIR
from tree.entities.colours import Colours
from tree.memory.rag.types import MemoryStructure

logger = logging.getLogger(__name__)

_FALLBACK_COLOUR = Colours.BLACK_LEVEL_1

_NODE_COLOURS: dict[str, str] = {
    "document": Colours.GREEN_LEVEL_3,
    "chunk": Colours.GREEN_LEVEL_2,
    "person": Colours.ORANGE_LEVEL_4,
    "object": Colours.ORANGE_LEVEL_2,
    "location": Colours.BROWN_LEVEL_4,
    "event": Colours.BROWN_LEVEL_2,
    "organization": Colours.BROWN_LEVEL_1,
    "preference": Colours.BLUE_LEVEL_2,
    "fact": Colours.BLUE_LEVEL_4,
}

_GRAPHOLOGY_CDN = "https://cdn.jsdelivr.net/npm/graphology@0.26.0/+esm"
_SIGMA_CDN = "https://cdn.jsdelivr.net/npm/sigma@3.0.3/+esm"
_D3_FORCE_CDN = "https://cdn.jsdelivr.net/npm/d3-force@3.0.0/+esm"

_NODE_SIZES: dict[str, int] = {"document": 10, "chunk:parent": 7, "chunk:child": 4}
_DEFAULT_NODE_SIZE = 6

_DEFAULT_FORCES: dict[str, float] = {
    "centre": 0.2,
    "gravity": 0.05,
    "repel": 8.0,
    "link": 0.3,
    "linkDistance": 80,
}
_DEFAULT_DISPLAY: dict[str, float | bool] = {
    "nodeSize": 1.0,
    "linkThickness": 1.0,
    "labelFade": 1,
    "arrows": True,
    "edgeLabels": True,
}


_NODE_META_FIELDS = ("subtype", "description", "confidence", "aliases", "created_at")
_EDGE_META_FIELDS = (
    "semantic_type",
    "confidence",
    "description",
    "valid_from",
    "valid_until",
)


def _curated_meta(row: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """Return the non-empty ``fields`` of a row as JSON-safe values.

    The hover card shows them. It leaves out the full ``properties`` to stay
    legible.
    """

    meta: dict[str, Any] = {}
    for key in fields:
        value = row.get(key)
        if value is None or value == "" or value == []:
            continue
        if isinstance(value, datetime):
            meta[key] = value.isoformat()
        elif isinstance(value, float):
            meta[key] = round(value, 3)
        elif isinstance(value, list):
            meta[key] = ", ".join(str(v) for v in value)
        else:
            meta[key] = value
    return meta


def _node_size(node_type: str, subtype: str | None) -> int:
    """Return the radius of a node. A subtype changes the radius of a chunk only."""

    if node_type == "chunk" and subtype:
        return _NODE_SIZES.get(f"chunk:{subtype}", _DEFAULT_NODE_SIZE)
    return _NODE_SIZES.get(node_type, _DEFAULT_NODE_SIZE)


def to_graph_payload(
    result: MemoryStructure,
    *,
    document_order: Literal["recency", "relevance"] = "recency",
) -> dict[str, Any]:
    """Build the **Graph payload** of a ``MemoryStructure``.

    The renderer drops an edge with a missing endpoint, so such an endpoint
    becomes a node of type ``unknown``.

    Rows with a ``doc_rank`` turn on the ``Documents`` slider. By ``recency`` the
    slider starts at ``query.full_graph_shown_docs``. By ``relevance`` it starts
    at every document, because ``top_k`` already limits a query result.

    A row has a ``child_count`` when the query pulled in none of the children of
    that parent chunk.

    The template multiplies the ``repel`` force by 30. The ``gravity`` force
    holds nodes without edges near the rest, and 0 turns it off. The
    ``nodeSize`` and ``linkThickness`` display values are multipliers.
    """

    nodes: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add_node(
        node_id: str,
        node_type: str,
        props: dict[str, Any],
        meta: dict[str, Any] | None = None,
        subtype: str | None = None,
        doc_rank: int | None = None,
        child_count: int | None = None,
    ) -> None:
        if not node_id or node_id in seen:
            return
        seen.add(node_id)
        name = _extract_display_name(node_id, node_type, props)
        node: dict[str, Any] = {
            "id": node_id,
            "type": node_type,
            "name": name,
            "label": _truncate(name, 40),
            "color": _NODE_COLOURS.get(node_type, _FALLBACK_COLOUR),
            "size": _node_size(node_type, subtype),
            "meta": meta or {},
        }
        if doc_rank is not None:
            node["docRank"] = doc_rank
        if child_count is not None:
            node["childCount"] = child_count
        nodes.append(node)

    for node in result.nodes:
        _add_node(
            str(node["_id"]),
            node.get("type", "unknown"),
            node.get("properties") or {},
            _curated_meta(node, _NODE_META_FIELDS),
            node.get("subtype"),
            node.get("doc_rank"),
            node.get("child_count"),
        )

    edges: list[dict[str, Any]] = []
    for edge in result.edges:
        src = str(edge.get("source_node_id", ""))
        tgt = str(edge.get("target_node_id", ""))
        if not src or not tgt:
            continue
        _add_node(src, "unknown", {})
        _add_node(tgt, "unknown", {})
        edges.append(
            {
                "source": src,
                "target": tgt,
                "type": edge.get("type", ""),
                "meta": _curated_meta(edge, _EDGE_META_FIELDS),
            }
        )

    controls: dict[str, Any] = {
        "forces": dict(_DEFAULT_FORCES),
        "display": dict(_DEFAULT_DISPLAY),
    }
    ranks = [node["docRank"] for node in nodes if "docRank" in node]
    if ranks:
        total = max(ranks)
        shown = total
        if document_order == "recency":
            query = app_config.query
            shown = min(query.full_graph_shown_docs, query.full_graph_max_docs, total)
        controls["documents"] = {
            "shown": shown,
            "total": total,
            "order": document_order,
        }

    return {"nodes": nodes, "edges": edges, "controls": controls}


def densify_document_ranks(payload: dict[str, Any]) -> dict[str, Any]:
    """Renumber ``docRank`` over the documents that a truncated payload draws.

    Truncated rows can hold rank 2 without rank 1, and the slider at 1 would
    then empty the canvas. A node whose document is not drawn loses its
    ``docRank`` and always shows.
    """

    documents = (payload.get("controls") or {}).get("documents")
    if not documents:
        return payload
    drawn = sorted(
        {
            node["docRank"]
            for node in payload["nodes"]
            if node["type"] == "document" and "docRank" in node
        }
    )
    dense = {rank: position for position, rank in enumerate(drawn, start=1)}

    nodes: list[dict[str, Any]] = []
    for node in payload["nodes"]:
        rank = node.get("docRank")
        if rank is None or dense.get(rank) == rank:
            nodes.append(node)
        elif rank in dense:
            nodes.append({**node, "docRank": dense[rank]})
        else:
            nodes.append({k: v for k, v in node.items() if k != "docRank"})

    controls = {k: v for k, v in payload["controls"].items() if k != "documents"}
    if drawn:
        shown = sum(rank <= documents["shown"] for rank in drawn)
        controls["documents"] = {
            **documents,
            "shown": max(shown, 1),
            "total": len(drawn),
        }
    return {**payload, "nodes": nodes, "controls": controls}


def _slugify(text: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:max_len].strip("-") or "graph"


def _default_graph_path(query: str) -> Path:
    """Return a path with a UTC stamp, so that a later render does not overwrite it."""

    stamp = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")
    return GRAPHS_DIR / f"{_slugify(query)}-{stamp}.html"


def _payload_noun(payload: dict[str, Any]) -> str:
    """Return the word for a payload in messages to the user.

    An **Embedding map** has no edges by design, so a message must not call it a
    graph.
    """

    return "embedding map" if payload.get("layout") == "fixed" else "graph"


def render_graph_html(payload: dict[str, Any]) -> str:
    """Render a **Graph payload** or an **Embedding map** payload as one HTML page.

    Every ``<`` in the data is escaped, so a label that holds ``</script>``
    cannot change how the page is parsed.
    """

    data_json = json.dumps(payload).replace("<", "\\u003c")
    return _FILE_HTML_BASE.replace("__DATA__", data_json)


def _render_graph_file(
    payload: dict[str, Any],
    query: str = "",
    output: Path | None = None,
) -> Path:
    """Write the page to ``output`` and return its path.

    The default is a new file under ``.tree/graphs/``.
    """

    html = render_graph_html(payload)

    path = output or _default_graph_path(query)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding="utf-8")
    noun = _payload_noun(payload)
    documents = (payload.get("controls") or {}).get("documents")
    counts = f"{len(payload['nodes'])} nodes, {len(payload['edges'])} edges"
    if noun == "embedding map":
        counts = f"{len(payload['nodes'])} points"
    elif documents:
        counts = (
            f"{documents['shown']} of {documents['total']} documents shown by "
            f"default, {counts}"
        )
    logger.info("Wrote self-contained %s HTML (%s) to %s", noun, counts, path)
    return path


def visualize_query_result(
    result: MemoryStructure,
    output: str | Path | None = None,
    *,
    open_browser: bool = True,
    query: str = "",
    document_order: Literal["recency", "relevance"] | None = None,
) -> Path:
    """Render a ``MemoryStructure`` to an HTML file and return its path.

    Args:
        output: Defaults to ``.tree/graphs/<query-slug>-<UTC-stamp>.html``.
        open_browser: Best effort. A host without a browser raises no error.
        query: Names the default file. It also sets the default
            ``document_order``, which is ``relevance`` with a query and
            ``recency`` without one.
        document_order: Set it when ``query`` holds a file name and not a
            query.
    """

    if document_order is None:
        document_order = "relevance" if query else "recency"
    payload = to_graph_payload(result, document_order=document_order)
    path = _render_graph_file(
        payload, query=query, output=Path(output) if output else None
    )

    if open_browser:
        try:
            webbrowser.open(path.resolve().as_uri())
        except Exception:  # noqa: BLE001
            logger.debug("Could not open a browser for %s", path, exc_info=True)

    return path


def _truncate(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    return text[: max_len - 3] + "..."


def _extract_display_name(node_id: str, node_type: str, props: dict) -> str:
    """Return the canonical name of a node, or the name part of its id.

    An id has the form ``{user_id}:{type}:{name}``. The name can hold more ``:``
    characters, as chunk ids do.
    """

    canonical = props.get("canonical_name") if isinstance(props, dict) else None
    if isinstance(canonical, str) and canonical.strip():
        return canonical

    parts = node_id.split(":", 2)
    if len(parts) == 3 and parts[1] == node_type:
        return parts[2]
    return node_id


_GRAPH_STYLE = """\
  <style>
    :root {
      --bg: #ffffff; --panel: #f5f6f8; --border: #d9dde4; --muted: #6b7280;
      --text: #1f2430; --accent1: #ea580c; --accent2: #f59e0b;
    }
    html, body { margin: 0; height: 100vh; background: var(--bg); color: var(--text);
      font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
      overflow: hidden; }
    #wrap { position: relative; width: 100%; height: 100%; display: flex; flex-direction: column; }

    #header { display: flex; align-items: center; gap: 14px; padding: 9px 14px;
      background: var(--panel); border-bottom: 1px solid var(--border); z-index: 3; }
    #brand { font-weight: 700; font-size: 15px; letter-spacing: 0.2px; color: #000000; }
    #counts { font-size: 12px; color: var(--muted); }
    #search { margin-left: auto; width: 240px; max-width: 45%; padding: 6px 10px;
      background: #ffffff; border: 1px solid var(--border); border-radius: 8px;
      color: var(--text); font-size: 12px; outline: none; }
    #warning { display: block; font-size: 12px; padding: 4px 9px; border-radius: 6px;
      background: #fff3bf; border: 1px solid #f08c00; color: #7c4a03; }
    /* A `display` rule overrides the `hidden` attribute. */
    #warning[hidden] { display: none; }
    #hulls-toggle { display: flex; align-items: center; gap: 5px; font-size: 12px;
      color: var(--muted); cursor: pointer; user-select: none; }
    #hulls-toggle[hidden] { display: none; }
    #search:focus { border-color: var(--accent1); }
    #search::placeholder { color: var(--muted); }

    #stage { position: relative; flex: 1; min-height: 0; }
    #sigma-container { width: 100%; height: 100%; }
    #overlay { position: absolute; inset: 0; pointer-events: none; z-index: 1; }

    #legend { position: absolute; top: 10px; right: 12px; font-size: 11px; z-index: 2;
      background: rgba(255,255,255,0.92); border: 1px solid var(--border);
      padding: 8px 10px; border-radius: 10px; max-height: 60%; overflow: auto; }
    #legend .title { color: var(--muted); text-transform: uppercase; letter-spacing: 0.6px;
      font-size: 9px; margin-bottom: 5px; }
    #legend div.row { display: flex; align-items: center; gap: 7px; margin: 3px 0; }
    #legend span.dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
    #legend span.size { margin-left: auto; padding-left: 10px; color: var(--muted); }

    #panel { position: absolute; top: 10px; left: 12px; z-index: 2; width: 190px;
      box-sizing: border-box; font-size: 11px; background: rgba(255,255,255,0.92);
      border: 1px solid var(--border); padding: 6px 10px; border-radius: 10px;
      max-height: calc(100% - 20px); overflow: auto; }
    #panel:has(#panel-body[hidden]) { width: auto; }
    #panel button { padding: 3px 8px; border-radius: 6px; cursor: pointer; font-size: 11px;
      background: var(--panel); color: var(--text); border: 1px solid var(--border); }
    #panel button:hover { border-color: var(--accent1); }
    #panel .panel-title { color: var(--muted); text-transform: uppercase; letter-spacing: 0.6px;
      font-size: 9px; margin: 8px 0 3px; }
    #panel .panel-row { padding: 2px 0; }
    #panel .panel-head { display: flex; justify-content: space-between; gap: 8px; }
    #panel .panel-head span:last-child { color: var(--muted); font-variant-numeric: tabular-nums; }
    #panel .panel-check { display: flex; align-items: center; justify-content: space-between;
      padding: 2px 0; cursor: pointer; }
    #panel input { margin: 2px 0 0; accent-color: var(--accent1); }
    #panel input[type=range] { width: 100%; }
    #panel .panel-buttons { display: flex; flex-wrap: wrap; gap: 5px; }

    #tooltip { position: absolute; z-index: 5; display: none; pointer-events: none;
      max-width: 300px; background: rgba(255,255,255,0.97); border: 1px solid var(--border);
      color: var(--text); font-size: 12px; padding: 7px 10px; border-radius: 8px;
      box-shadow: 0 4px 16px rgba(0,0,0,0.18); word-break: break-word; }
    #tooltip.show { display: block; }
    #tooltip .tt-title { font-weight: 600; }

    #tooltip .meta { margin-top: 5px; }
    .meta-row { display: flex; gap: 8px; font-size: 11px; margin: 2px 0; }
    .meta-k { color: var(--muted); flex: 0 0 auto; min-width: 62px; text-transform: capitalize; }
    .meta-v { color: var(--text); flex: 1; word-break: break-word; }

    #zoom { position: absolute; right: 12px; bottom: 12px; z-index: 3;
      display: flex; flex-direction: column; gap: 6px; }
    #zoom button { width: 32px; height: 32px; border-radius: 8px; cursor: pointer;
      background: var(--panel); color: var(--text); border: 1px solid var(--border);
      font-size: 15px; line-height: 1; display: flex; align-items: center; justify-content: center; }
    #zoom button:hover { border-color: var(--accent1); color: var(--accent2); }
  </style>"""

_BODY_MARKUP = """\
  <div id="wrap">
    <div id="header">
      <span id="brand">Tree: Your Rooted Memory</span>
      <span id="counts">loading…</span>
      <div id="warning" hidden></div>
      <label id="hulls-toggle" hidden><input type="checkbox" id="hulls"> Cluster hulls</label>
      <input id="search" type="search" placeholder="Search nodes…" autocomplete="off" />
    </div>
    <div id="stage">
      <div id="sigma-container"></div>
      <canvas id="overlay"></canvas>
      <div id="panel">
        <button id="panel-toggle" type="button">Controls</button>
        <div id="panel-body"></div>
      </div>
      <div id="legend"></div>
      <div id="tooltip"></div>
      <div id="zoom">
        <button id="zoom-in" title="Zoom in">+</button>
        <button id="zoom-out" title="Zoom out">−</button>
        <button id="zoom-fit" title="Fit to view">⊡</button>
      </div>
    </div>
  </div>"""

_RENDER_JS = """\
    const countsEl = document.getElementById("counts");

    /** The metadata comes from user content and ends up in `innerHTML`. */
    function esc(s) {
      return String(s).replace(/[&<>"']/g, (c) =>
        ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }
    function metaRows(meta) {
      const keys = meta ? Object.keys(meta) : [];
      if (!keys.length) return "";
      return '<div class="meta">' + keys.map((k) =>
        '<div class="meta-row"><span class="meta-k">' + esc(k) +
        '</span><span class="meta-v">' + esc(meta[k]) + "</span></div>"
      ).join("") + "</div>";
    }

    /**
     * An **Embedding map** has no edges, so its header shows the payload `summary`.
     * A count of 0 edges would look like a broken graph.
     *
     * The `data-*` attributes on `body` report the state of the page to headless
     * checks. Nothing that the page draws depends on them.
     */
    function render(payload) {
      const { nodes, edges } = payload;
      const container = document.getElementById("sigma-container");
      container.innerHTML = "";
      const panelBody = document.getElementById("panel-body");
      panelBody.textContent = "";
      delete document.body.dataset.docs;
      document.getElementById("panel").hidden = !nodes.length;

      if (!nodes.length) { countsEl.textContent = "No graph data returned."; return; }

      /**
       * A fixed layout keeps the stored UMAP coordinates. A force pass would move
       * every point away from the position it was clustered at.
       */
      const isFixed = payload.layout === "fixed";
      const legendRows = Array.isArray(payload.legend) ? payload.legend : null;
      const display = Object.assign(
        { nodeSize: 1, linkThickness: 1, labelFade: 1, arrows: true, edgeLabels: true },
        payload.controls && payload.controls.display);

      countsEl.textContent = isFixed && typeof payload.summary === "string"
        ? payload.summary.replace(/^Embedding map(?: for )?:? ?/, "")
        : nodes.length + " nodes · " + edges.length + " edges";
      const hullsEnabled = legendRows !== null && typeof payload.hulls === "boolean";

      /** Keep equal to `NOISE_COLOUR` in `embeddings.py`. Every negative cluster id is noise. */
      const NOISE_COLOUR = "#9e9e9e";
      const colourByCluster = new Map(
        (legendRows || []).filter((r) => typeof r.cluster_id === "number")
          .map((r) => [r.cluster_id, r.color]));
      const colourOf = (n) => n.color ?? colourByCluster.get(n.cluster_id)
        ?? (n.cluster_id < 0 ? NOISE_COLOUR : "#d5d8de");

      const nodeById = new Map(nodes.map((n) => [n.id, n]));
      const drawnEdges = edges.filter((e) => nodeById.has(e.source) && nodeById.has(e.target));

      const documents = payload.controls && payload.controls.documents;
      const ORDER_LABEL = { recency: "Most recent", relevance: "Most relevant" };
      let docLimit = documents ? documents.shown : Infinity;
      function isVisible(id) {
        const rank = nodeById.get(id).docRank;
        return rank == null || rank <= docLimit;
      }

      /**
       * Numeric `fx` and `fy` mark a **Pinned node**, with or without a simulation.
       * d3 places the nodes whose `x` and `y` are undefined.
       */
      const simNodes = nodes.map((n) => ({
        id: n.id,
        x: isFixed ? n.x : undefined,
        y: isFixed ? n.y : undefined,
        fx: null,
        fy: null,
      }));
      const simById = new Map(simNodes.map((s) => [s.id, s]));

      const REPEL_SCALE = 30;
      const forces = isFixed ? null : payload.controls.forces;
      const visibleSimNodes = () => simNodes.filter((s) => isVisible(s.id));
      /**
       * Build new links on every call. `forceLink` replaces the ids with node objects,
       * so a reused link would keep pointing at a hidden node. A self-loop has zero
       * length, and `forceLink` would divide by it.
       */
      const visibleLinks = () => drawnEdges
        .filter((e) => e.source !== e.target && isVisible(e.source) && isVisible(e.target))
        .map((e) => ({ source: e.source, target: e.target }));
      let sim = null;
      if (!isFixed) {
        sim = forceSimulation(visibleSimNodes())
          .force("centre", forceCenter(0, 0).strength(forces.centre))
          .force("gravityX", forceX(0).strength(forces.gravity))
          .force("gravityY", forceY(0).strength(forces.gravity))
          .force("repel", forceManyBody().strength(-forces.repel * REPEL_SCALE))
          .force("link", forceLink(visibleLinks()).id((s) => s.id)
            .strength(forces.link).distance(forces.linkDistance));
      }
      let paused = false;
      /** Raise `alpha` first. A bare restart ticks once on a cooled layout. */
      function reheat() {
        if (sim && !paused) sim.alpha(0.5).restart();
      }

      /**
       * graphology throws on parallel edges without `multi`. Sigma reserves the node
       * attribute `type` for its render program, so the node type is in `nodeType`.
       * Sigma throws on a non-numeric `x` or `y`, and it fits its camera to hidden
       * nodes too. A hidden node therefore sits at the origin.
       */
      const graph = new Graph({ type: "directed", multi: true });
      for (const n of nodes) {
        const s = simById.get(n.id);
        const shown = isVisible(n.id);
        graph.addNode(n.id, {
          label: n.label ?? "",
          nodeType: n.type,
          color: colourOf(n),
          size: n.size,
          hidden: !shown,
          x: shown ? s.x : 0,
          y: shown ? s.y : 0,
        });
      }
      for (const e of drawnEdges) {
        graph.addEdge(e.source, e.target, {
          label: e.type, type: "arrow", size: 1.2, color: "#c2c8d2",
          relType: e.type, meta: e.meta || {},
        });
      }

      const state = { search: "", selection: new Set(), hovered: null, hoveredEdge: null };

      const renderer = new Sigma(graph, container, {
        renderEdgeLabels: display.edgeLabels,
        enableEdgeEvents: true,
        defaultEdgeType: "arrow",
        labelColor: { color: "#1f2430" },
        edgeLabelColor: { color: "#6b7280" },
        labelSize: 11,
        edgeLabelSize: 9,
        labelRenderedSizeThreshold: display.labelFade,
        labelDensity: 0.7,
        /**
         * Chunks are the most numerous nodes, so most of them show no label. A chunk
         * in a group selection gets only its ring, because Sigma would draw a label
         * box per chunk over the document.
         */
        nodeReducer: (node, data) => {
          const res = Object.assign({}, data);
          res.size = data.size * display.nodeSize;
          const searching = state.search && !(data.label || "").toLowerCase().includes(state.search);
          const selected = state.selection.has(node);
          const lone = selected && state.selection.size === 1;
          const quietChunk = !state.search && data.nodeType === "chunk"
            && state.hovered !== node && !lone;
          if (searching) { res.color = "#d5d8de"; res.label = ""; }
          else if (quietChunk) { res.label = ""; }
          if (selected) res.zIndex = 2;
          if (lone || (selected && data.nodeType !== "chunk")) res.highlighted = true;
          return res;
        },
        edgeReducer: (edge, data) => {
          const res = Object.assign({}, data);
          res.size = data.size * display.linkThickness;
          res.type = display.arrows ? "arrow" : "line";
          if (state.search) res.color = "#e6e8ec";
          return res;
        },
      });
      document.body.dataset.layout = isFixed ? "fixed" : "live";
      /**
       * Asks for one camera fit when the layout settles after the slider reveals
       * documents. A drag, a marquee or a pan cancels it, because the user then
       * controls the camera.
       */
      let fitOnSettle = false;

      if (sim) {
        sim.on("tick", () => {
          for (const s of sim.nodes()) graph.mergeNodeAttributes(s.id, { x: s.x, y: s.y });
          if (document.body.dataset.sim !== "running") document.body.dataset.sim = "running";
        });
        sim.on("end", () => {
          document.body.dataset.sim = "settled";
          if (fitOnSettle) { fitOnSettle = false; autoFit(); }
        });
      }

      /**
       * Sigma emits a click or a double click when a drag or a marquee ends, because
       * the handler prevented the default of the move. It must not change the
       * selection. Each press resets the flag, because a release outside the canvas
       * emits no click.
       */
      let pointerMoved = false;

      /**
       * Sigma reads any two clicks within 300 ms as a double click and emits no
       * click for the second one. The double click handlers call the click functions
       * so that the second click still counts.
       */
      function clickOnNode(node, shiftKey) {
        if (shiftKey) { if (!state.selection.delete(node)) state.selection.add(node); }
        else state.selection = new Set([node]);
        renderer.refresh();
      }
      function clickOnStage(shiftKey) {
        if (shiftKey) return;
        state.selection.clear();
        renderer.refresh();
      }
      renderer.on("clickNode", ({ node, event }) => {
        if (pointerMoved) return;
        clickOnNode(node, event.original.shiftKey);
      });
      renderer.on("clickStage", ({ event }) => {
        if (pointerMoved) return;
        clickOnStage(event.original.shiftKey);
      });
      document.addEventListener("keydown", (e) => {
        if (e.key !== "Escape") return;
        if (marquee) { marquee.cancelled = true; drawOverlay(); return; }
        if (!state.selection.size) return;
        state.selection.clear();
        renderer.refresh();
      });

      const tooltip = document.getElementById("tooltip");
      function placeTooltipAt(vp, above) {
        const rect = container.getBoundingClientRect();
        const tw = tooltip.offsetWidth, th = tooltip.offsetHeight, gap = 12;
        const left = Math.max(8, Math.min(vp.x + gap, rect.width - tw - 8));
        const top = above
          ? Math.max(8, vp.y - th - gap)
          : Math.max(8, Math.min(vp.y - th / 2, rect.height - th - 8));
        tooltip.style.left = left + "px";
        tooltip.style.top = top + "px";
      }
      function edgeMidViewport(edge) {
        const [s, t] = graph.extremities(edge);
        const a = graph.getNodeAttributes(s), b = graph.getNodeAttributes(t);
        return renderer.graphToViewport({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
      }
      function positionTooltip() {
        if (state.hovered) {
          const a = graph.getNodeAttributes(state.hovered);
          placeTooltipAt(renderer.graphToViewport({ x: a.x, y: a.y }), true);
        } else if (state.hoveredEdge) {
          placeTooltipAt(edgeMidViewport(state.hoveredEdge), false);
        }
      }
      renderer.on("enterNode", ({ node }) => {
        const n = nodeById.get(node);
        if (!n) return;
        let card;
        if (isFixed) {
          const { cluster, ...rest } = n.meta || {};
          card = Object.assign({ type: n.type }, cluster === undefined ? {} : { cluster },
            { document: n.name }, rest);
        } else {
          card = Object.assign({ type: n.type }, n.meta);
        }
        if (n.childCount != null) card["child chunks"] = n.childCount + " (not shown)";
        tooltip.innerHTML = '<div class="tt-title">' + esc(n.name) + "</div>" + metaRows(card);
        tooltip.classList.add("show");
        state.hovered = node;
        positionTooltip();
        renderer.refresh();
        container.style.cursor = "pointer";
      });
      renderer.on("leaveNode", () => {
        state.hovered = null;
        tooltip.classList.remove("show");
        renderer.refresh();
        container.style.cursor = "default";
      });
      renderer.on("enterEdge", ({ edge }) => {
        const a = graph.getEdgeAttributes(edge);
        const title = a.relType || a.label || "related";
        tooltip.innerHTML = '<div class="tt-title">' + esc(title) + "</div>" + metaRows(a.meta);
        tooltip.classList.add("show");
        state.hoveredEdge = edge;
        positionTooltip();
        container.style.cursor = "pointer";
      });
      renderer.on("leaveEdge", () => {
        state.hoveredEdge = null;
        tooltip.classList.remove("show");
        container.style.cursor = "default";
      });
      renderer.on("afterRender", positionTooltip);

      const searchEl = document.getElementById("search");
      searchEl.oninput = () => { state.search = searchEl.value.trim().toLowerCase(); renderer.refresh(); };

      const camera = renderer.getCamera();
      document.getElementById("zoom-in").onclick = () => camera.animatedZoom();
      document.getElementById("zoom-out").onclick = () => camera.animatedUnzoom();
      /**
       * Only this function gives the viewport back to Sigma. A settled simulation no
       * longer ticks, so without `refresh` Sigma would fit to old positions.
       */
      function fitView() {
        renderer.setCustomBBox(null);
        renderer.refresh();
        return camera.animatedReset();
      }
      document.getElementById("zoom-fit").onclick = () => { fitView(); };

      window.addEventListener("resize", () => renderer.refresh());

      /** Pixels. Same as `draggedEventsTolerance` in Sigma. */
      const DRAG_THRESHOLD = 3;
      /**
       * The viewport stays frozen after the first gesture. If Sigma took it back on
       * release, it would fit the new extent, and the dropped node would land 60 to
       * 100 px away from the cursor.
       */
      function freezeViewport() {
        if (!renderer.getCustomBBox()) renderer.setCustomBBox(renderer.getBBox());
      }

      /**
       * Held nodes become **Pinned node**s on drop. Carried nodes are the direct
       * `part_of` children of the held nodes, and the drop releases them. A
       * `part_of` edge points from the child to the parent.
       */
      function dragSetFor(nodeId) {
        const held = state.selection.has(nodeId) ? new Set(state.selection) : new Set([nodeId]);
        const carried = new Set();
        for (const id of held) {
          graph.forEachInEdge(id, (edge, attrs, source) => {
            if (attrs.relType === "part_of" && !held.has(source)
              && simById.get(source).fx == null
              && !graph.getNodeAttribute(source, "hidden")) carried.add(source);
          });
        }
        return { held, carried };
      }

      /**
       * Set only for the left button. Sigma reports a press of any button but the
       * release of the left one only, so after a right click the node would follow
       * the pointer.
       */
      let press = null;
      let drag = null;
      /**
       * In viewport pixels. Esc sets `cancelled` and keeps the object, because the
       * button is still down and the next moves would pan the camera.
       */
      let marquee = null;
      let pan = null;
      renderer.on("downNode", (e) => {
        if (e.event.original.button !== 0) return;
        pointerMoved = false;
        press = { node: e.node, x: e.event.x, y: e.event.y };
      });
      function startMarquee(e) {
        if (e.event.original.button !== 0) return;
        pointerMoved = false;
        if (!e.event.original.shiftKey) { pan = { x: e.event.x, y: e.event.y }; return; }
        marquee = { x0: e.event.x, y0: e.event.y, x1: e.event.x, y1: e.event.y };
      }
      renderer.on("downStage", startMarquee);
      renderer.on("downEdge", startMarquee);

      /**
       * `fx` and `fy` keep the drag set rigid. `alphaTarget` keeps the simulation hot,
       * so the free neighbours follow.
       */
      function startDrag() {
        freezeViewport();
        const { held, carried } = dragSetFor(press.node);
        const members = [...held, ...carried].map((id) => {
          const s = simById.get(id);
          const at = graph.getNodeAttributes(id);
          s.fx = at.x;
          s.fy = at.y;
          return { s, x0: at.x, y0: at.y, carried: carried.has(id) };
        });
        drag = { carried, members, anchor: renderer.viewportToGraph({ x: press.x, y: press.y }) };
        if (sim && !paused) sim.alphaTarget(0.3).restart();
      }

      /**
       * A lost release (focus loss, a system dialog) leaves the captor pressed, and it
       * would pan the camera under the bare pointer. `handleUp` resets the captor and
       * emits the missing `mouseup`.
       */
      const captor = renderer.getMouseCaptor();
      captor.on("mousemovebody", (e) => {
        if (pan) {
          if (e.original.buttons === 0) pan = null;
          else if (Math.hypot(e.x - pan.x, e.y - pan.y) >= DRAG_THRESHOLD) { fitOnSettle = false; pan = null; }
          return;
        }
        if (!press && !marquee) return;
        e.preventSigmaDefault();
        e.original.preventDefault();
        e.original.stopPropagation();
        if (e.original.buttons === 0) { captor.handleUp(e.original); return; }
        if (marquee && marquee.cancelled) return;
        const from = press || { x: marquee.x0, y: marquee.y0 };
        if (!pointerMoved && Math.hypot(e.x - from.x, e.y - from.y) < DRAG_THRESHOLD) return;
        if (!pointerMoved) {
          pointerMoved = true;
          fitOnSettle = false;
          if (press) startDrag(); else freezeViewport();
        }
        if (marquee) {
          marquee.x1 = e.x;
          marquee.y1 = e.y;
          drawOverlay();
          return;
        }
        const pos = renderer.viewportToGraph(e);
        const dx = pos.x - drag.anchor.x, dy = pos.y - drag.anchor.y;
        for (const m of drag.members) {
          m.s.fx = m.s.x = m.x0 + dx;
          m.s.fy = m.s.y = m.y0 + dy;
          graph.mergeNodeAttributes(m.s.id, { x: m.s.x, y: m.s.y });
        }
      });

      function selectInside(box) {
        const left = Math.min(box.x0, box.x1), right = Math.max(box.x0, box.x1);
        const top = Math.min(box.y0, box.y1), bottom = Math.max(box.y0, box.y1);
        const inside = new Set();
        graph.forEachNode((id, a) => {
          const shown = renderer.getNodeDisplayData(id);
          if (!shown || shown.hidden) return;
          const vp = renderer.graphToViewport({ x: a.x, y: a.y });
          if (vp.x >= left && vp.x <= right && vp.y >= top && vp.y <= bottom) inside.add(id);
        });
        state.selection = inside;
        renderer.refresh();
      }

      captor.on("mouseup", () => {
        if (marquee) {
          const box = marquee;
          marquee = null;
          if (pointerMoved && !box.cancelled) selectInside(box); else drawOverlay();
        }
        if (drag) {
          for (const m of drag.members) if (m.carried) { m.s.fx = null; m.s.fy = null; }
          if (sim) sim.alphaTarget(0);
          drag = null;
          drawOverlay();
        }
        press = null;
        pan = null;
      });

      renderer.on("doubleClickNode", (e) => {
        e.preventSigmaDefault();
        if (pointerMoved) return;
        const shiftKey = e.event.original.shiftKey;
        const s = simById.get(e.node);
        if (shiftKey || !s || s.fx == null) { clickOnNode(e.node, shiftKey); return; }
        s.fx = null;
        s.fy = null;
        reheat();
        drawOverlay();
      });
      renderer.on("doubleClickStage", (e) => {
        e.preventSigmaDefault();
        if (pointerMoved) return;
        clickOnStage(e.event.original.shiftKey);
      });

      let rows;
      if (legendRows) {
        rows = legendRows.map((r) =>
          '<div class="row"><span class="dot" style="background:' + esc(r.color) + '"></span>' +
          "<span>" + esc(r.label) + "</span>" +
          (r.size === undefined || r.size === null
            ? ""
            : '<span class="size">· ' + esc(r.size) + "</span>") + "</div>"
        ).join("");
      } else {
        const colorByType = new Map(nodes.map((n) => [n.type, colourOf(n)]));
        rows = [...colorByType.entries()].sort((a, b) => a[0].localeCompare(b[0]))
          .map(([t, c]) => '<div class="row"><span class="dot" style="background:' + c + '"></span>' + t + "</div>")
          .join("");
      }
      document.getElementById("legend").innerHTML = '<div class="title">Legend</div>' + rows;

      if (payload.warning) {
        const warningEl = document.getElementById("warning");
        warningEl.textContent = payload.warning;
        warningEl.hidden = false;
      }

      const checkbox = document.getElementById("hulls");
      const byCluster = new Map();
      if (hullsEnabled) {
        const toggle = document.getElementById("hulls-toggle");
        toggle.hidden = false;
        checkbox.checked = payload.hulls;
        checkbox.onchange = drawOverlay;
        for (const n of nodes) {
          if (typeof n.cluster_id !== "number" || n.cluster_id < 0) continue;
          let entry = byCluster.get(n.cluster_id);
          if (!entry) { entry = { color: colourOf(n), ids: [] }; byCluster.set(n.cluster_id, entry); }
          entry.ids.push(n.id);
        }
      }
      /** Andrew's monotone chain. */
      function convexHull(points) {
        const pts = points.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
        const cross = (o, a, b) =>
          (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
        const build = (seq) => {
          const out = [];
          for (const p of seq) {
            while (out.length >= 2 && cross(out[out.length - 2], out[out.length - 1], p) <= 0) out.pop();
            out.push(p);
          }
          out.pop();
          return out;
        };
        return build(pts).concat(build(pts.slice().reverse()));
      }
      function rgba(hex, alpha) {
        const m = /^#?([0-9a-f]{6})$/i.exec(String(hex));
        if (!m) return hex;
        const v = parseInt(m[1], 16);
        return "rgba(" + ((v >> 16) & 255) + "," + ((v >> 8) & 255) + "," + (v & 255) + "," + alpha + ")";
      }

      const overlay = document.getElementById("overlay");
      const overlayCtx = overlay.getContext("2d");
      /**
       * Draws what Sigma cannot draw. A handler calls it directly when Sigma has
       * nothing to render, for example on a still camera. Setting the canvas width
       * also clears the canvas. Carried nodes have `fx` and `fy` only during the
       * drag, so they get no pin dot.
       */
      function drawOverlay() {
        const dpr = window.devicePixelRatio || 1;
        const width = container.offsetWidth, height = container.offsetHeight;
        overlay.width = Math.round(width * dpr);
        overlay.height = Math.round(height * dpr);
        overlay.style.width = width + "px";
        overlay.style.height = height + "px";
        overlayCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
        if (hullsEnabled && checkbox.checked) {
          for (const { color, ids } of byCluster.values()) {
            if (ids.length < 3) continue;
            const hull = convexHull(ids.map((id) => {
              const a = graph.getNodeAttributes(id);
              return [a.x, a.y];
            }));
            if (hull.length < 3) continue;
            overlayCtx.beginPath();
            hull.forEach((p, i) => {
              const vp = renderer.graphToViewport({ x: p[0], y: p[1] });
              if (i === 0) overlayCtx.moveTo(vp.x, vp.y); else overlayCtx.lineTo(vp.x, vp.y);
            });
            overlayCtx.closePath();
            overlayCtx.fillStyle = rgba(color, 0.12);
            overlayCtx.fill();
            overlayCtx.lineWidth = 1.5;
            overlayCtx.strokeStyle = rgba(color, 0.6);
            overlayCtx.stroke();
          }
        }
        overlayCtx.fillStyle = "#1f2430";
        for (const s of simNodes) {
          if (s.fx == null || (drag && drag.carried.has(s.id))) continue;
          const shown = renderer.getNodeDisplayData(s.id);
          if (!shown || shown.hidden) continue;
          const a = graph.getNodeAttributes(s.id);
          const vp = renderer.graphToViewport({ x: a.x, y: a.y });
          overlayCtx.beginPath();
          overlayCtx.arc(vp.x, vp.y, 0.35 * renderer.scaleSize(shown.size), 0, 2 * Math.PI);
          overlayCtx.fill();
        }
        overlayCtx.strokeStyle = "#ea580c";
        overlayCtx.lineWidth = 2;
        for (const id of state.selection) {
          const shown = renderer.getNodeDisplayData(id);
          if (!shown || shown.hidden) continue;
          const a = graph.getNodeAttributes(id);
          const vp = renderer.graphToViewport({ x: a.x, y: a.y });
          overlayCtx.beginPath();
          overlayCtx.arc(vp.x, vp.y, renderer.scaleSize(shown.size) + 3, 0, 2 * Math.PI);
          overlayCtx.stroke();
        }
        if (marquee && !marquee.cancelled) {
          const x = Math.min(marquee.x0, marquee.x1), y = Math.min(marquee.y0, marquee.y1);
          const w = Math.abs(marquee.x1 - marquee.x0), h = Math.abs(marquee.y1 - marquee.y0);
          overlayCtx.fillStyle = "rgba(234,88,12,0.08)";
          overlayCtx.fillRect(x, y, w, h);
          overlayCtx.lineWidth = 1;
          overlayCtx.setLineDash([4, 3]);
          overlayCtx.strokeRect(x + 0.5, y + 0.5, w, h);
          overlayCtx.setLineDash([]);
        }
      }
      document.getElementById("panel-toggle").onclick = () => { panelBody.hidden = !panelBody.hidden; };
      const resets = [];
      function panelSection(title) {
        const section = document.createElement("div");
        const head = document.createElement("div");
        head.className = "panel-title";
        head.textContent = title;
        section.appendChild(head);
        panelBody.appendChild(section);
        return section;
      }
      /** Set the bounds before the value, because a range input clamps its value to them. */
      function rangeRow(section, label, min, max, step, value, decimals, apply,
        format = (v) => v.toFixed(decimals)) {
        const row = document.createElement("div");
        row.className = "panel-row";
        const head = document.createElement("div");
        head.className = "panel-head";
        const name = document.createElement("span");
        name.textContent = label;
        const readout = document.createElement("span");
        const input = document.createElement("input");
        input.type = "range";
        input.min = min;
        input.max = max;
        input.step = step;
        const show = (v) => { input.value = v; readout.textContent = format(v); };
        show(value);
        input.oninput = () => { const v = parseFloat(input.value); show(v); apply(v); };
        resets.push(() => { show(value); apply(value); });
        head.append(name, readout);
        row.append(head, input);
        section.appendChild(row);
      }
      function checkboxRow(section, label, checked, apply) {
        const row = document.createElement("label");
        row.className = "panel-check";
        const name = document.createElement("span");
        name.textContent = label;
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = checked;
        input.onchange = () => apply(input.checked);
        resets.push(() => { input.checked = checked; apply(checked); });
        row.append(name, input);
        section.appendChild(row);
      }
      function actionButton(row, label, onClick) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = label;
        button.onclick = onClick;
        row.appendChild(button);
        return button;
      }

      function showDocumentCounts() {
        let shownNodes = 0, shownEdges = 0;
        for (const n of nodes) if (isVisible(n.id)) shownNodes++;
        for (const e of drawnEdges) if (isVisible(e.source) && isVisible(e.target)) shownEdges++;
        countsEl.textContent = docLimit + " of " + documents.total + " documents · "
          + shownNodes + " nodes · " + shownEdges + " edges";
        document.body.dataset.docs = docLimit + "/" + documents.total;
      }
      /** The angle of the spiral on which d3 places new nodes. */
      const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));
      /**
       * d3 would scatter the new nodes through the documents already on screen, so
       * each revealed document starts as its own small spiral. It starts one link
       * distance outside the layout, or inside the viewport when the camera is
       * frozen, so that it lands on screen.
       */
      function seedRevealed() {
        const owned = new Set(sim.nodes());
        const frozen = renderer.getCustomBBox() != null;
        let cx = 0, cy = 0, rx, ry, inView = () => true;
        if (frozen) {
          const { width, height } = renderer.getDimensions();
          const a = renderer.viewportToGraph({ x: 0, y: 0 });
          const b = renderer.viewportToGraph({ x: width, y: height });
          const [x0, x1] = [Math.min(a.x, b.x), Math.max(a.x, b.x)];
          const [y0, y1] = [Math.min(a.y, b.y), Math.max(a.y, b.y)];
          cx = (x0 + x1) / 2; cy = (y0 + y1) / 2;
          rx = (x1 - x0) / 4; ry = (y1 - y0) / 4;
          inView = (s) => s.x >= x0 && s.x <= x1 && s.y >= y0 && s.y <= y1;
        } else {
          let radius = 0;
          for (const s of owned) radius = Math.max(radius, Math.hypot(s.x, s.y));
          rx = ry = radius + forces.linkDistance;
        }
        const byRank = new Map();
        for (const s of simNodes) {
          if (owned.has(s) || !isVisible(s.id) || s.fx != null) continue;
          if (s.x != null && inView(s)) continue;
          const rank = nodeById.get(s.id).docRank;
          if (!byRank.has(rank)) byRank.set(rank, []);
          byRank.get(rank).push(s);
        }
        for (const [rank, group] of byRank) {
          const at = rank * GOLDEN_ANGLE;
          group.forEach((s, i) => {
            const r = 10 * Math.sqrt(0.5 + i), a = i * GOLDEN_ANGLE;
            s.x = cx + rx * Math.cos(at) + r * Math.cos(a);
            s.y = cy + ry * Math.sin(at) + r * Math.sin(a);
            s.vx = 0; s.vy = 0;
          });
        }
      }
      /** Freezes a frozen camera again after the fit, so that a later drag does not refit it. */
      function autoFit() {
        const wasFrozen = renderer.getCustomBBox() != null;
        fitView().then(() => { if (wasFrozen) freezeViewport(); });
      }
      /**
       * Set the nodes before the links, because d3 throws on a link to a node that it
       * does not own. While paused, a reveal fits at once and again after Resume,
       * because Resume expands the layout past the first fit.
       */
      function applyDocumentLimit(n) {
        const revealing = n > docLimit;
        docLimit = n;
        for (const id of [...state.selection]) if (!isVisible(id)) state.selection.delete(id);
        if (state.hovered && !isVisible(state.hovered)) {
          state.hovered = null;
          tooltip.classList.remove("show");
        }
        if (state.hoveredEdge && !graph.extremities(state.hoveredEdge).every(isVisible)) {
          state.hoveredEdge = null;
          tooltip.classList.remove("show");
        }
        if (sim) {
          seedRevealed();
          sim.nodes(visibleSimNodes());
          sim.force("link").links(visibleLinks());
        }
        graph.updateEachNodeAttributes((id, attrs) => {
          const s = simById.get(id), visible = isVisible(id);
          return Object.assign(attrs, { hidden: !visible, x: visible ? s.x : 0, y: visible ? s.y : 0 });
        });
        reheat();
        showDocumentCounts();
        renderer.refresh();
        if (revealing) {
          if (sim) fitOnSettle = true;
          if (!sim || paused) autoFit();
        }
      }
      if (documents) {
        rangeRow(panelSection("Documents"), ORDER_LABEL[documents.order], 1, documents.total, 1, documents.shown, 0,
          applyDocumentLimit, (v) => v + " of " + documents.total);
        showDocumentCounts();
      }

      if (forces) {
        const section = panelSection("Forces");
        rangeRow(section, "Centre force", 0, 1, 0.01, forces.centre, 2,
          (v) => { sim.force("centre").strength(v); reheat(); });
        rangeRow(section, "Gravity", 0, 0.5, 0.01, forces.gravity, 2,
          (v) => { sim.force("gravityX").strength(v); sim.force("gravityY").strength(v); reheat(); });
        rangeRow(section, "Repel force", 0, 20, 0.01, forces.repel, 2,
          (v) => { sim.force("repel").strength(-v * REPEL_SCALE); reheat(); });
        rangeRow(section, "Link force", 0, 1, 0.01, forces.link, 2,
          (v) => { sim.force("link").strength(v); reheat(); });
        rangeRow(section, "Link distance", 0, 500, 1, forces.linkDistance, 0,
          (v) => { sim.force("link").distance(v); reheat(); });
      }

      const displaySection = panelSection("Display");
      rangeRow(displaySection, "Node size", 0.2, 3, 0.05, display.nodeSize, 2,
        (v) => { display.nodeSize = v; renderer.refresh(); });
      rangeRow(displaySection, "Link thickness", 0.2, 3, 0.05, display.linkThickness, 2,
        (v) => { display.linkThickness = v; renderer.refresh(); });
      rangeRow(displaySection, "Label fade", 0, 12, 0.5, display.labelFade, 1,
        (v) => renderer.setSetting("labelRenderedSizeThreshold", v));
      checkboxRow(displaySection, "Arrows", display.arrows,
        (on) => { display.arrows = on; renderer.refresh(); });
      checkboxRow(displaySection, "Edge labels", display.edgeLabels,
        (on) => renderer.setSetting("renderEdgeLabels", on));

      const actionRow = document.createElement("div");
      actionRow.className = "panel-buttons";
      panelSection("Actions").appendChild(actionRow);
      if (forces) {
        const pause = actionButton(actionRow, "Pause", () => {
          paused = !paused;
          pause.textContent = paused ? "Resume" : "Pause";
          if (paused) { sim.stop(); document.body.dataset.sim = "paused"; }
          else reheat();
        });
      }
      actionButton(actionRow, "Unpin all", () => {
        for (const s of simNodes) { s.fx = null; s.fy = null; }
        drawOverlay();
        reheat();
      });
      actionButton(actionRow, "Reset to defaults", () => {
        for (const reset of resets) reset();
      });

      renderer.on("afterRender", drawOverlay);
      renderer.on("resize", drawOverlay);
      drawOverlay();
    }"""

_FILE_HTML_TEMPLATE = """\
<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8" />
  <meta name="color-scheme" content="light" />
__STYLE__
</head>
<body>
__BODY__
  <script type="module">
    import Graph from "__GRAPHOLOGY_CDN__";
    import Sigma from "__SIGMA_CDN__";
    import { forceSimulation, forceLink, forceManyBody, forceCenter, forceX, forceY } from "__D3_FORCE_CDN__";

__RENDER_JS__

    const DATA = __DATA__;
    render(DATA);
  </script>
</body>
</html>"""


def _resolve_static(template: str) -> str:
    """Fill every template token except ``__DATA__``.

    The templates are plain strings with tokens, because JavaScript braces would
    clash with an f-string. The libraries load as ES modules, because Sigma v3
    ships no UMD global.
    """

    return (
        template.replace("__STYLE__", _GRAPH_STYLE)
        .replace("__BODY__", _BODY_MARKUP)
        .replace("__RENDER_JS__", _RENDER_JS)
        .replace("__GRAPHOLOGY_CDN__", _GRAPHOLOGY_CDN)
        .replace("__SIGMA_CDN__", _SIGMA_CDN)
        .replace("__D3_FORCE_CDN__", _D3_FORCE_CDN)
    )


_FILE_HTML_BASE = _resolve_static(_FILE_HTML_TEMPLATE)
