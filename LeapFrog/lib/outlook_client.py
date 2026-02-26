"""
Utility for interacting with Microsoft Outlook (Graph API) via O365 library.
Handles authentication and message fetching.
"""

import os
import logging
from pathlib import Path
from O365 import Account, FileSystemTokenBackend

logger = logging.getLogger(__name__)

class OutlookClient:
    def __init__(self, client_id=None, tenant_id=None, token_path=None):
        self.client_id = client_id or os.getenv("AZURE_CLIENT_ID")
        self.tenant_id = tenant_id or os.getenv("AZURE_TENANT_ID")
        
        # Token will be stored locally to avoid re-auth
        if not token_path:
            token_path = Path("LeapFrog/data/cache/outlook_token.txt")
        token_path.parent.mkdir(parents=True, exist_ok=True)
        
        self.token_backend = FileSystemTokenBackend(
            token_path=str(token_path.parent), 
            token_filename=token_path.name
        )
        
        self.account = Account(
            (self.client_id, None), # Client Secret not needed for Public Client (Native)
            tenant_id=self.tenant_id,
            token_backend=self.token_backend
        )

    def authenticate(self):
        """Perform OAuth2 authentication. 
        If token exists and is valid, it returns True.
        If not, it triggers the console-based auth flow.
        """
        if self.account.is_authenticated:
            return True
            
        # Scopes for reading mail
        scopes = ['https://graph.microsoft.com/Mail.Read']
        
        url, state = self.account.conure_auth_flow(scopes=scopes)
        print(f"Please visit this URL to authenticate: {url}")
        
        # User must paste the resulting URL here
        auth_response = input("Paste the full redirected URL here: ")
        result = self.account.conure_auth_flow_step2(auth_response, state)
        
        return result

    def fetch_messages(self, folder_name="Inbox", keywords=None, limit=25):
        """Fetch recent messages from a specific folder filtered by keywords."""
        if not self.account.is_authenticated:
            raise RuntimeError("Account not authenticated. Run authenticate() first.")
            
        mailbox = self.account.mailbox()
        folder = mailbox.get_folder(folder_name=folder_name)
        
        query = folder.new_query()
        if keywords:
            # Simple keyword search in subject or body
            # Microsoft Graph supports OData filters
            # Example: "contains(subject, 'Offering') or contains(body, 'Offering')"
            filter_parts = []
            for k in keywords:
                filter_parts.append(f"contains(subject, '{k}')")
                filter_parts.append(f"contains(body, '{k}')")
            query.on_attribute('subject').contains(keywords[0]) # Simplified for now
            # For complex queries, better to use raw OData or multiple passes
            
        messages = folder.get_messages(limit=limit, query=query, download_attachments=True)
        
        out = []
        for m in messages:
            out.append({
                "event_id": f"outlook:{m.object_id}",
                "source": "OUTLOOK",
                "received_at_utc": m.received.isoformat(),
                "event_time_utc": m.received.isoformat(),
                "ticker_raw": "", # Need to extract from body
                "headline": m.subject,
                "body_text": m.body,
                "sender": m.sender.address
            })
        return out
