from fastapi import Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.embedding_client_manager import LocalEndpointEmbeddings, embedding_client_manager
from app.clients.es_client_manager import es_client_manager
from app.clients.mysql_client_manager import dw_mysql_client_manager, meta_mysql_client_manager
from app.clients.qdrant_client_manager import qdrant_client_manager
from app.repository.es.value_es_repository import ValueESRepository
from app.repository.mysql.dw_mysql_repository import DWMySQLRepository
from app.repository.mysql.meta_mysql_repository import MetaMySQLRepository
from app.repository.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repository.qdrant.metric_qdrant_repository import MetricQdrantRepository
from app.service.query_service import QueryService


async def get_meta_session():
    if meta_mysql_client_manager.session_factory is None:
        raise RuntimeError("Meta MySQL client is not initialized")
    async with meta_mysql_client_manager.session_factory() as session:
        yield session


async def get_dw_session():
    if dw_mysql_client_manager.session_factory is None:
        raise RuntimeError("DW MySQL client is not initialized")
    async with dw_mysql_client_manager.session_factory() as session:
        yield session


async def get_embedding_client() -> LocalEndpointEmbeddings:
    if embedding_client_manager.client is None:
        raise HTTPException(status_code=503, detail="Embedding client unavailable")
    return embedding_client_manager.client


async def get_column_qdrant_repository():
    if qdrant_client_manager.client is None:
        raise RuntimeError("Qdrant client is not initialized")
    return ColumnQdrantRepository(qdrant_client_manager.client)


async def get_value_es_repository():
    if es_client_manager.client is None:
        raise RuntimeError("Elasticsearch client is not initialized")
    return ValueESRepository(es_client_manager.client)


async def get_metric_qdrant_repository():
    if qdrant_client_manager.client is None:
        raise RuntimeError("Qdrant client is not initialized")
    return MetricQdrantRepository(qdrant_client_manager.client)


async def get_meta_mysql_repository(session: AsyncSession = Depends(get_meta_session)):
    return MetaMySQLRepository(session)


async def get_dw_mysql_repository(session: AsyncSession = Depends(get_dw_session)):
    return DWMySQLRepository(session)


async def get_query_service(
    embedding_client: LocalEndpointEmbeddings = Depends(get_embedding_client),
    column_qdrant_repository: ColumnQdrantRepository = Depends(get_column_qdrant_repository),
    value_es_repository: ValueESRepository = Depends(get_value_es_repository),
    metric_qdrant_repository: MetricQdrantRepository = Depends(get_metric_qdrant_repository),
    meta_mysql_repository: MetaMySQLRepository = Depends(get_meta_mysql_repository),
    dw_mysql_repository: DWMySQLRepository = Depends(get_dw_mysql_repository),
) -> QueryService:
    return QueryService(
        embedding_client=embedding_client,
        column_qdrant_repository=column_qdrant_repository,
        value_es_repository=value_es_repository,
        metric_qdrant_repository=metric_qdrant_repository,
        meta_mysql_repository=meta_mysql_repository,
        dw_mysql_repository=dw_mysql_repository,
    )
