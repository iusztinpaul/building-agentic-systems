"""Tags shared by Prefect and Opik.

Import a combination from here instead of writing tag strings, so that a Prefect
run and its Opik trace carry the same tags. Indexing and clustering carry no
offline or online tag, because the run that calls them has it.

The MCP tools and the dream consolidation use another family of tags. It says
whether the work writes memory (``ingestion``) or reads it (``retrieval``), and
where it runs (``mcp`` or ``batch``).
"""

TAG_INGESTION = "ingestion"
TAG_RETRIEVAL = "retrieval"
TAG_BATCH = "batch"
TAG_MCP = "mcp"

TAG_DATA_PIPELINE = "data-pipeline"
TAG_MEMORY_PIPELINE = "memory-pipeline"
TAG_OFFLINE = "offline"
TAG_ONLINE = "online"

TAGS_DATA_OFFLINE = [TAG_DATA_PIPELINE, TAG_OFFLINE]
TAGS_DATA_ONLINE = [
    TAG_DATA_PIPELINE,
    TAG_ONLINE,
]
TAGS_EXTRACTION = [
    TAG_MEMORY_PIPELINE,
    TAG_OFFLINE,
]
TAGS_INDEXING = [TAG_MEMORY_PIPELINE]
TAGS_CLUSTERING = [TAG_MEMORY_PIPELINE]

TAGS_INGESTION_BATCH = [TAG_INGESTION, TAG_BATCH]
TAGS_INGESTION_MCP = [TAG_INGESTION, TAG_MCP]
TAGS_RETRIEVAL_MCP = [TAG_RETRIEVAL, TAG_MCP]
TAGS_MCP = [TAG_MCP]
