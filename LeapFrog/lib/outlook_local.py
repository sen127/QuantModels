"""
Utility for interacting with the LOCAL Microsoft Outlook App on macOS via AppleScript.
"""

import subprocess
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

class OutlookLocalClient:
    def __init__(self):
        pass

    def _run_applescript(self, script):
        """Execute AppleScript and return output."""
        try:
            process = subprocess.Popen(
                ['osascript', '-e', script],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            out, err = process.communicate()
            if err:
                logger.error(f"AppleScript Error: {err}")
            return out
        except Exception as e:
            logger.error(f"Failed to execute AppleScript: {e}")
            return ""

    def fetch_recent_messages(self, keywords=None, limit=20):
        """
        Talks to local Apple Mail app.
        Targets the 'Bocconi' account and its 'Inbox'.
        """
        script = f'''
        tell application "Mail"
            try
                set output to ""
                set msgCount to 0
                
                -- Direct access to account and mailbox as verified in debug
                try
                    set targetAccount to account "Bocconi"
                    set targetMailbox to mailbox "Inbox" of targetAccount
                on error
                    return "ERROR: Could not find account Bocconi or its Inbox."
                end try
                
                set theMessages to messages of targetMailbox
                set totalMsgs to count of theMessages
                if totalMsgs is 0 then return "EMPTY"
                
                -- Reverse loop to get newest first
                repeat with i from totalMsgs to 1 by -1
                    if msgCount < {limit} then
                        set msg to item i of theMessages
                        try
                            set msgId to (id of msg) as string
                            set msgSub to (subject of msg) as string
                            set msgBody to (content of msg) as string
                            set msgDate to (date received of msg) as string
                            
                            set output to output & msgId & "||" & msgSub & "||" & msgDate & "||" & msgBody & "==ENDMSG=="
                            set msgCount to msgCount + 1
                        end try
                    end if
                end repeat
                return output
            on error errMsg
                return "ERROR:" & errMsg
            end try
        end tell
        '''
        
        raw_output = self._run_applescript(script)
        
        if not raw_output:
            return []
            
        if raw_output.startswith("ERROR:"):
            logger.error(f"Mail App Error: {raw_output}")
            print(f"Debug: {raw_output}")
            return []
            
        if raw_output.strip() == "EMPTY":
            return []

        messages = []
        raw_msgs = raw_output.split("==ENDMSG==")
        
        for raw in raw_msgs:
            if "||" not in raw:
                continue
            parts = raw.split("||")
            if len(parts) >= 4:
                headline = parts[1].strip()
                body = parts[3].strip()
                received_at = parts[2].strip()
                
                match = False
                if keywords:
                    for k in keywords:
                        if k.lower() in headline.lower() or k.lower() in body.lower():
                            match = True
                            break
                else:
                    match = True
                
                if match:
                    messages.append({
                        "event_id": f"mail_local:{parts[0].strip()}",
                        "source": "MAIL_LOCAL",
                        "headline": headline,
                        "received_at_str": received_at if received_at else datetime.now().isoformat(), 
                        "body_text": body,
                        "received_at_utc": datetime.now().isoformat(),
                        "event_time_utc": datetime.now().isoformat()
                    })
        
        return messages