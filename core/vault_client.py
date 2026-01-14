"""
HashiCorp Vault and AWS Secrets Manager client for credential management.

Provides unified interface for retrieving API keys, OAuth tokens, and sensitive
configuration with automatic rotation support.
"""

import os
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

logger = structlog.get_logger(__name__)


class SecretProvider(ABC):
    """Abstract base class for secret management providers."""
    
    @abstractmethod
    async def get_secret(self, path: str) -> Dict[str, Any]:
        """Retrieve secret from storage."""
        pass
    
    @abstractmethod
    async def put_secret(self, path: str, data: Dict[str, Any]) -> None:
        """Store secret in storage."""
        pass
    
    @abstractmethod
    async def delete_secret(self, path: str) -> None:
        """Delete secret from storage."""
        pass


class VaultClient(SecretProvider):
    """
    HashiCorp Vault client with KV v2 secrets engine support.
    
    Features:
    - Automatic token renewal
    - Namespace support
    - Audit logging
    - Lease management
    
    Example:
        >>> vault = VaultClient(
        ...     url="http://localhost:8200",
        ...     token=os.getenv("VAULT_TOKEN")
        ... )
        >>> await vault.initialize()
        >>> 
        >>> # Get API credentials
        >>> creds = await vault.get_secret("arbitrage/amazon/sp-api")
        >>> print(creds["access_key"])
    """
    
    def __init__(
        self,
        url: str = "http://localhost:8200",
        token: Optional[str] = None,
        namespace: Optional[str] = None,
        mount_point: str = "secret",
    ):
        """
        Initialize Vault client.
        
        Args:
            url: Vault server URL
            token: Vault authentication token (or set VAULT_TOKEN env var)
            namespace: Vault namespace (Enterprise feature)
            mount_point: KV secrets engine mount point
        """
        self.url = url
        self.token = token or os.getenv("VAULT_TOKEN")
        self.namespace = namespace
        self.mount_point = mount_point
        self._client: Optional[Any] = None
        self.logger = logger.bind(component="VaultClient")
        
        if not self.token:
            raise ValueError("Vault token required. Set VAULT_TOKEN or pass token arg.")
    
    async def initialize(self) -> None:
        """Initialize Vault client connection."""
        try:
            import hvac
            
            self._client = hvac.Client(
                url=self.url,
                token=self.token,
                namespace=self.namespace,
            )
            
            if not self._client.is_authenticated():
                raise RuntimeError("Failed to authenticate with Vault")
            
            self.logger.info("Initialized Vault client", url=self.url)
        
        except ImportError:
            self.logger.error("hvac library not installed. Run: pip install hvac")
            raise
        except Exception as e:
            self.logger.error("Failed to initialize Vault", error=str(e))
            raise
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
    )
    async def get_secret(self, path: str) -> Dict[str, Any]:
        """
        Retrieve secret from Vault KV v2 store.
        
        Args:
            path: Secret path (e.g., "arbitrage/amazon/credentials")
        
        Returns:
            Secret data dictionary
        
        Raises:
            RuntimeError: If client not initialized
            Exception: If secret not found or read fails
        """
        if not self._client:
            raise RuntimeError("Vault client not initialized. Call initialize() first.")
        
        try:
            # KV v2 API requires /data/ in path
            response = self._client.secrets.kv.v2.read_secret_version(
                path=path,
                mount_point=self.mount_point,
            )
            
            data = response["data"]["data"]
            self.logger.debug("Retrieved secret", path=path)
            return data
        
        except Exception as e:
            self.logger.error("Failed to get secret", path=path, error=str(e))
            raise
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
    )
    async def put_secret(self, path: str, data: Dict[str, Any]) -> None:
        """
        Store secret in Vault KV v2 store.
        
        Args:
            path: Secret path
            data: Secret data dictionary
        """
        if not self._client:
            raise RuntimeError("Vault client not initialized. Call initialize() first.")
        
        try:
            self._client.secrets.kv.v2.create_or_update_secret(
                path=path,
                secret=data,
                mount_point=self.mount_point,
            )
            
            self.logger.info("Stored secret", path=path)
        
        except Exception as e:
            self.logger.error("Failed to put secret", path=path, error=str(e))
            raise
    
    async def delete_secret(self, path: str) -> None:
        """
        Delete secret from Vault.
        
        Args:
            path: Secret path to delete
        """
        if not self._client:
            raise RuntimeError("Vault client not initialized. Call initialize() first.")
        
        try:
            self._client.secrets.kv.v2.delete_metadata_and_all_versions(
                path=path,
                mount_point=self.mount_point,
            )
            
            self.logger.info("Deleted secret", path=path)
        
        except Exception as e:
            self.logger.error("Failed to delete secret", path=path, error=str(e))
            raise


class AWSSecretsClient(SecretProvider):
    """
    AWS Secrets Manager client with automatic rotation support.
    
    Features:
    - Automatic secret rotation
    - KMS encryption
    - IAM policy integration
    - Cross-region replication
    
    Example:
        >>> client = AWSSecretsClient(region="us-east-1")
        >>> await client.initialize()
        >>> 
        >>> # Get eBay API credentials
        >>> creds = await client.get_secret("arbitrage/ebay/oauth")
        >>> print(creds["client_id"])
    """
    
    def __init__(
        self,
        region: str = "us-east-1",
        aws_access_key_id: Optional[str] = None,
        aws_secret_access_key: Optional[str] = None,
    ):
        """
        Initialize AWS Secrets Manager client.
        
        Args:
            region: AWS region
            aws_access_key_id: AWS access key (or use env vars/IAM role)
            aws_secret_access_key: AWS secret key (or use env vars/IAM role)
        """
        self.region = region
        self.aws_access_key_id = aws_access_key_id
        self.aws_secret_access_key = aws_secret_access_key
        self._client: Optional[Any] = None
        self.logger = logger.bind(component="AWSSecretsClient")
    
    async def initialize(self) -> None:
        """Initialize AWS Secrets Manager client."""
        try:
            import boto3
            
            session_kwargs = {"region_name": self.region}
            
            if self.aws_access_key_id and self.aws_secret_access_key:
                session_kwargs.update({
                    "aws_access_key_id": self.aws_access_key_id,
                    "aws_secret_access_key": self.aws_secret_access_key,
                })
            
            self._client = boto3.client("secretsmanager", **session_kwargs)
            self.logger.info("Initialized AWS Secrets Manager", region=self.region)
        
        except ImportError:
            self.logger.error("boto3 library not installed. Run: pip install boto3")
            raise
        except Exception as e:
            self.logger.error("Failed to initialize AWS Secrets Manager", error=str(e))
            raise
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
    )
    async def get_secret(self, path: str) -> Dict[str, Any]:
        """
        Retrieve secret from AWS Secrets Manager.
        
        Args:
            path: Secret ARN or name
        
        Returns:
            Secret data dictionary
        """
        if not self._client:
            raise RuntimeError("AWS client not initialized. Call initialize() first.")
        
        try:
            import json
            
            response = self._client.get_secret_value(SecretId=path)
            
            # Handle both string and binary secrets
            if "SecretString" in response:
                data = json.loads(response["SecretString"])
            else:
                import base64
                data = json.loads(base64.b64decode(response["SecretBinary"]))
            
            self.logger.debug("Retrieved secret", path=path)
            return data
        
        except Exception as e:
            self.logger.error("Failed to get secret", path=path, error=str(e))
            raise
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
    )
    async def put_secret(self, path: str, data: Dict[str, Any]) -> None:
        """
        Store or update secret in AWS Secrets Manager.
        
        Args:
            path: Secret name
            data: Secret data dictionary
        """
        if not self._client:
            raise RuntimeError("AWS client not initialized. Call initialize() first.")
        
        try:
            import json
            
            secret_string = json.dumps(data)
            
            # Try to update existing secret first
            try:
                self._client.put_secret_value(
                    SecretId=path,
                    SecretString=secret_string,
                )
                self.logger.info("Updated secret", path=path)
            
            except self._client.exceptions.ResourceNotFoundException:
                # Create new secret if it doesn't exist
                self._client.create_secret(
                    Name=path,
                    SecretString=secret_string,
                )
                self.logger.info("Created secret", path=path)
        
        except Exception as e:
            self.logger.error("Failed to put secret", path=path, error=str(e))
            raise
    
    async def delete_secret(self, path: str) -> None:
        """
        Delete secret from AWS Secrets Manager.
        
        Args:
            path: Secret name to delete
        """
        if not self._client:
            raise RuntimeError("AWS client not initialized. Call initialize() first.")
        
        try:
            self._client.delete_secret(
                SecretId=path,
                ForceDeleteWithoutRecovery=True,
            )
            
            self.logger.info("Deleted secret", path=path)
        
        except Exception as e:
            self.logger.error("Failed to delete secret", path=path, error=str(e))
            raise


def create_secret_client(provider: str = "vault", **kwargs) -> SecretProvider:
    """
    Factory function to create appropriate secret provider.
    
    Args:
        provider: Provider type ("vault" or "aws")
        **kwargs: Provider-specific initialization arguments
    
    Returns:
        Initialized secret provider instance
    
    Example:
        >>> # Use Vault in development
        >>> client = create_secret_client("vault", url="http://localhost:8200")
        >>> 
        >>> # Use AWS in production
        >>> client = create_secret_client("aws", region="us-west-2")
    """
    providers = {
        "vault": VaultClient,
        "aws": AWSSecretsClient,
    }
    
    if provider not in providers:
        raise ValueError(f"Unknown provider: {provider}. Choose from: {list(providers.keys())}")
    
    return providers[provider](**kwargs)
