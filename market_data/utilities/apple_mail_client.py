"""
Shared Utility for interacting with the native macOS Mail App via AppleScript.
"""

import subprocess
import logging
import time
import tempfile
from pathlib import Path
from datetime import datetime
import pandas as pd

logger = logging.getLogger(__name__)


class AppleMailClient:
    def __init__(self, account_name="Bocconi"):
        self.account_name = account_name

    def _run_applescript(self, script, args=None):
        """Execute AppleScript and return output."""
        try:
            cmd = ['osascript', '-e', script]
            if args:
                cmd.extend([str(a) for a in args])
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding='utf-8'
            )
            out, err = process.communicate(timeout=300) # 5 min timeout per chunk
            if err:
                # Filter out benign warnings
                if "Warning: To see properties of an element" not in err:
                     logger.error(f"AppleScript Error: {err.strip()}")
            return out
        except Exception as e:
            logger.error(f"Failed to execute AppleScript: {e}")
            return ""

    def _fetch_all_message_metadata(self, where_clause):
        """
        Pass 1: Quickly grab metadata (ID and date) for all matching messages.
        """
        script = f'''
        tell application "Mail"
            try
                set output to ""
                set targetAccount to first account whose name contains "{self.account_name}"
                set targetMailbox to first mailbox of targetAccount whose name is "Inbox"
                set matchingMessages to (messages of targetMailbox {where_clause})
                if (count of matchingMessages) is 0 then return "EMPTY"
                
                repeat with msg in matchingMessages
                    set output to output & (id of msg as string) & "::" & ((date received of msg) as string) & "
"
                end repeat
                return output
            on error errMsg
                return "ERROR:" & errMsg
            end try
        end tell
        '''
        return self._run_applescript(script)

    def _fetch_content_chunk(self, message_ids):
        """
        Fetch full content for a small chunk of message IDs efficiently.
        """
        id_list_str = ", ".join([f'"{msg_id}"' for msg_id in message_ids])
        script = f'''
        set idList to {{{id_list_str}}}
        set outList to {{}}
        
        tell application "Mail"
            try
                set targetAccount to first account whose name contains "{self.account_name}"
                set targetMailbox to first mailbox of targetAccount whose name is "Inbox"
                
                repeat with msgId in idList
                    -- Using 'whose' filter is faster than manual iteration
                    set theMessages to (messages of targetMailbox whose id is (msgId as integer))
                    if (count of theMessages) > 0 then
                        set msg to item 1 of theMessages
                        try
                            set msgSub to (subject of msg) as string
                            set msgSender to (sender of msg) as string
                            set msgDate to (date received of msg) as string
                            set msgContent to (content of msg) as string
                            set end of outList to msgId & "||" & msgSub & "||" & msgSender & "||" & msgDate & "||" & msgContent
                        end try
                    end if
                end repeat
                
                set AppleScript's text item delimiters to "==ENDMSG=="
                return outList as string
            on error errMsg
                return "ERROR:" & errMsg
            end try
        end tell
        '''
        return self._run_applescript(script)

    def fetch_messages(self, sender_contains=None, subject_contains=None, limit=50):
        """
        Fetches messages from the configured account's Inbox using a chunked two-pass method.
        """
        conditions = []
        if sender_contains:
            conditions.append(f'sender contains "{sender_contains}"')
        if subject_contains:
            conditions.append(f'subject contains "{subject_contains}"')
        
        where_clause = "whose " + " and ".join(conditions) if conditions else ""
        
        # 1. Fetch all metadata
        raw_metadata = self._fetch_all_message_metadata(where_clause)
        if not raw_metadata or raw_metadata.startswith("ERROR:") or raw_metadata.strip() == "EMPTY":
            logger.error(f"Apple Mail metadata fetch failed or returned empty: {raw_metadata.strip()}")
            return []

        # 2. Parse and Sort in Python
        all_messages_meta = []
        for line in raw_metadata.strip().splitlines():
            if "::" in line:
                try:
                    msg_id, date_str = line.strip().split("::", 1)
                    dt_obj = pd.to_datetime(date_str)
                    all_messages_meta.append({'id': msg_id, 'date': dt_obj})
                except Exception as e:
                    logger.warning(f"Could not parse date line: '{line}'. Error: {e}. Skipping.")
        
        if not all_messages_meta:
            return []
        
        all_messages_meta.sort(key=lambda x: x['date'], reverse=True)
        
        ids_to_fetch = [meta['id'] for meta in all_messages_meta[:limit]]
        if not ids_to_fetch:
            return []

        # 3. Fetch full content in CHUNKS to prevent timeout
        final_messages = []
        chunk_size = 50
        num_chunks = (len(ids_to_fetch) + chunk_size - 1) // chunk_size
        
        logger.info(f"Fetching content for {len(ids_to_fetch)} messages in {num_chunks} chunks...")
        
        for i in range(0, len(ids_to_fetch), chunk_size):
            chunk_ids = ids_to_fetch[i:i + chunk_size]
            current_chunk_idx = (i // chunk_size) + 1
            
            logger.info(f"  -> Chunk {current_chunk_idx}/{num_chunks} ({len(chunk_ids)} messages)...")
            
            raw_content_output = self._fetch_content_chunk(chunk_ids)
            
            if not raw_content_output or raw_content_output.startswith("ERROR:"):
                logger.error(f"    Chunk {current_chunk_idx} failed: {raw_content_output.strip()}")
                continue

            raw_msgs = raw_content_output.split("==ENDMSG==")
            for raw in raw_msgs:
                if "||" not in raw:
                    continue
                parts = raw.split("||")
                if len(parts) >= 5:
                    final_messages.append({
                        "msg_id": parts[0].strip(),
                        "subject": parts[1].strip(),
                        "sender": parts[2].strip(),
                        "received_at": parts[3].strip(),
                        "content": "||".join(parts[4:]).strip(),
                        "ingested_at_utc": datetime.utcnow().isoformat()
                    })
        
        return final_messages

    def send_email(self, to_recipient, subject, content, sender_account=None):
        account_to_use = sender_account if sender_account else self.account_name
        script = '''
        on run argv
            try
                set toRecipient to item 1 of argv
                set mailSubject to item 2 of argv
                set mailContent to item 3 of argv
                set accountName to item 4 of argv
                tell application "Mail"
                    set theSender to missing value
                    repeat with acc in accounts
                        if name of acc is accountName then
                            set theSender to acc
                            exit repeat
                        end if
                    end repeat
                    if theSender is missing value then
                        return "ERROR: Account '" & accountName & "' not found."
                    end if
                    set newMessage to make new outgoing message with properties {{subject:mailSubject, content:mailContent, visible:false}}
                    tell newMessage
                        make new to recipient at end of to recipients with properties {{address:toRecipient}}
                        try
                            set sender to (item 1 of (get email addresses of theSender))
                        end try
                    end tell
                    send newMessage
                end tell
                return "SUCCESS"
            on error errMsg number errNum
                return "ERROR: " & errNum & " " & errMsg
            end try
        end run
        '''
        return self._run_applescript(script, [to_recipient, subject, content, account_to_use])
