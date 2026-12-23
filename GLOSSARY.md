# Glossary

This file gives one name to each concept of **Tree** that is easy to confuse with another or that a docstring references in bold. The code holds how each concept works.

| Term | Meaning |
|---|---|
| **Batch** | The group of items that one **ETL-phase task** processes inside a single **Worker** run. Not a **Shard**, which is what the whole run gets. |
| **Child chunk** | A small piece of a **Parent chunk**, and the only chunk level that has an embedding. |
| **Clean step** | The first stage of the memory pipeline, which normalises text and drops boilerplate lines. Not **Main-content extraction**, which runs earlier and only on web sources. |
| **Clustering run** | One pass that groups a user's **Child chunk**s into **Memory cluster**s and computes their **Embedding map** coordinates. |
| **Contextual header** | The document title and the heading path that are placed before a **Child chunk**'s content when it is embedded. It is not stored in that content. |
| **Coordinator** | The flow that splits the work of a pipeline and dispatches the **Worker** runs. Do not call it an orchestrator, because that word means Prefect here. |
| **Dedicated endpoint** | A model server that Modal generates and runs without serving code from us. Not our own Modal App, which is the other **Serving path**. |
| **Deployment** | A Prefect flow that is registered under a name. Not a **Worker**, which is one run of a Deployment. For Modal models, say "serving". |
| **Document** | A normalised source record in the `documents` collection. Not the `document` row in the **`memory` collection**, which is the root of a chunk hierarchy. |
| **Embedding map** | The 2-D scatter plot of a user's **Child chunk**s, coloured by **Memory cluster**. It has no edges, so do not call it a graph. |
| **Embedding reset** | The operation that empties one user's stored embeddings and keeps the rows. Not a **Mode reset**, which deletes the rows of all users. |
| **Embedding role** | Which side of retrieval a text is on: `query` or `document`. Not a **Memory mode** or a **Search mode**. |
| **ETL-phase task** | A Prefect task that runs one phase over a whole **Batch**. Not a **Worker**, which is a flow run. |
| **Full graph** | The `graphrag` view of the whole memory without a query. |
| **Graph download** | The MCP resource (`graphs://`) that serves a **Graph file** to its owner. |
| **Graph file** | One rendered view, stored compressed in MongoDB for a short time. |
| **Graph payload** | The nodes and edges that a view hands to the **Graph renderer**, already named, coloured, and sized. Not the raw MongoDB rows, and not the rendered HTML. |
| **Graph renderer** | The one browser-side stack that draws every view as an interactive HTML page. |
| **Ingest receipt** | The answer to an ingest request: the source, whether it is a duplicate, and the run that was started. |
| **Main-content extraction** | The web-ingestion step that keeps the article of an HTML page. Not the **Clean step**, which runs later and on every source. |
| **Memory cluster** | A group of **Child chunk**s with similar embeddings. Not a graph node. |
| **`memory` collection** | The one MongoDB collection that holds the documents, chunks, entities, and edges of both **Memory mode**s. Do not call it the knowledge graph collection, because in `rag` it has no edges. |
| **Memory mode** | How much of the memory system runs: `rag` or `graphrag`. Not a **Search mode**. |
| **Memory structure** | The view of how a user's memory is organised: the chunk tree in `rag`, the knowledge graph in `graphrag`. |
| **Minimum match ratio** | The share of a query's distinct content words that a row must contain to count as a text match. Not `query.min_vector_score`, which filters the vector matches. |
| **Modal catalog** | The list in `default.yaml` of the models that we may serve on Modal. Not Modal's own endpoint catalog, which lists what a **Dedicated endpoint** can serve. |
| **Mode reset** | The operation that deletes the memory of all users and keeps their **Document**s, so that you can switch the **Memory mode**. Not an **Embedding reset**. |
| **Offline phase** | One of the four blocks of the offline pipeline that you can switch on or off: data, extraction, indexing, and clustering. |
| **Parent chunk** | A large section of a document. Retrieval returns it and the LLM extracts entities from it, but it is never embedded. |
| **Parent-document retrieval** | Retrieval that searches the **Child chunk**s and returns the **Parent chunk**s that contain them. |
| **Pinned node** | A node in a rendered view that stays where the user dropped it. Not a selected node, because selection only decides what a drag moves together. |
| **Platform** | A family of sources that the data **Coordinator** groups together: Substack, YouTube, web, Hugging Face, or local files. Not a source type, because one Platform can have several. |
| **Pre-warm** | The step that boots every Modal server that a run needs before its first document. Not the **Warm gate**, which it calls. |
| **Proxy token** | The Modal workspace credential that a request needs to reach any of our Modal servers. Not the Modal CLI token, which authorises deploys, and not `HF_TOKEN`, which downloads weights. |
| **Request user** | The user that an MCP request runs as. Not the `user_id` parameter that an operator passes to a pipeline run. |
| **Search mode** | Which halves of the hybrid search answered one query: `hybrid`, `text_only`, or `vector_only`. Not a **Memory mode**, which describes the server. |
| **Serving path** | How a **Modal catalog** model is served: by a **Dedicated endpoint** or by our own Modal App. Do not call it a deployment, because a **Deployment** is a Prefect flow. |
| **Session-end hook** | The Claude Code hook that saves a finished session to memory. |
| **Shard** | The part of the work that one **Worker** run gets: a slice of the **Document** ids in the memory pipeline, and a **Platform**'s sources or a **Window** in the data pipeline. Not a **Batch**. |
| **Text search index** | The Atlas Search index behind the text half of the hybrid search. Not the `vector_index`. |
| **Thin MCP flow** | A flow that ingests a single URL, called by the **URL router**. Not the offline data pipeline, which ingests in **Batch**es. |
| **Tool error envelope** | The one JSON shape in which every MCP tool reports a failure. |
| **Transcript fallback chain** | The order in which the YouTube pipeline tries its **Transcript fetcher**s. |
| **Transcript fetcher** | A backend that returns the transcripts of a list of YouTube videos. |
| **URL router** | The dispatcher that picks the pipeline for a single URL by its domain. It serves online ingestion only. |
| **Warm gate** | The mechanism that waits for a sleeping Modal server to boot before a client calls it. Not the **Pre-warm**, which runs once at the start of a run. |
| **Window** | A slice of a Hugging Face dataset that one **Worker** run ingests. Not a **Batch**. |
| **Worker** | One flow run that processes one **Shard**. Not a machine or a container. |
