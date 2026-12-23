"""Clustering of **Child chunk** embeddings for the **Embedding map**.

Clustering works the same in both memory modes, so this package must not import
``graph/`` or ``pipeline.py``. It re-exports nothing, so that importing
``clustering.types`` does not load numpy.
"""
