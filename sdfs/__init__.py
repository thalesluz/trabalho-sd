"""SDFS — Sistema Distribuído de Armazenamento e Sincronização de Arquivos."""

__version__ = "1.0.0"

from .client import Client, ClientFaults, TransferResult  # noqa: E402
from .server import FileServer, ServerFaults  # noqa: E402
from .sync import SyncClient, SyncReport  # noqa: E402

__all__ = ["Client", "ClientFaults", "TransferResult", "FileServer", "ServerFaults",
           "SyncClient", "SyncReport", "__version__"]
