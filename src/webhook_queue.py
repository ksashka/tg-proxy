import asyncio
import json
import logging
import re
import time
from queue import Queue, Empty, Full
from threading import Thread
from typing import Dict, Any, Optional
import aiohttp


logger = logging.getLogger(__name__)


def mask_token_in_url(text: str) -> str:
    """
    Маскирует токен бота в тексте (включая URL), заменяя внутреннюю часть на звездочки.
    """
    # Регулярное выражение для поиска токенов ботов в тексте (URL или просто токены)
    # Telegram bot tokens have the format: digits:letters (typically 10-20 digits followed by a colon and a long string of characters)
    bot_token_pattern = r'(\d{8,20}:[a-zA-Z0-9_-]{20,})'

    def replace_token(match):
        token = match.group(0)
        # Keep first 5 and last 5 characters, mask the middle with *
        if len(token) > 10:
            return f"{token[:5]}***{token[-5:]}"
        else:
            return f"***"

    return re.sub(bot_token_pattern, replace_token, text)


class WebhookQueueProcessor:
    """Handles webhook processing using a queue-based approach with threading"""

    def __init__(self, target_webhook_url: str, headers: Dict[str, str], 
                 webhook_timeout: int = 60, max_retries: int = 3):
        self.target_webhook_url = target_webhook_url
        self.headers = headers
        self.webhook_timeout = webhook_timeout
        self.max_retries = max_retries
        
        # Create queue for webhook data
        self.queue = Queue(maxsize=100)  # Limit queue size to prevent memory issues
        
        # Start consumer thread
        self.consumer_thread = Thread(target=self._consume_webhooks, daemon=True)
        self.consumer_thread.start()
        
    def _consume_webhooks(self):
        """Consumer thread that processes webhook data from the queue"""
        while True:
            try:
                # Get webhook data from queue with timeout
                webhook_data = self.queue.get(timeout=1)
                
                # Process the webhook
                self._send_webhook(webhook_data)
                
                # Mark task as done
                self.queue.task_done()
                
            except Empty:
                # Queue is empty, continue loop
                continue
            except Exception as e:
                logger.error(f"Error in webhook consumer thread: {str(e)}")
                # Still need to mark task as done if there was an error
                try:
                    self.queue.task_done()
                except ValueError:
                    # Queue was already marked done, ignore
                    pass
    
    def _send_webhook(self, webhook_data: Dict[str, Any]) -> bool:
        """Send webhook data using asyncio in a separate thread"""
        # Create a new event loop for this thread
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        
        try:
            result = loop.run_until_complete(
                self._async_send_webhook(webhook_data)
            )
            return result
        except Exception as e:
            logger.error(f"Error sending webhook in thread: {str(e)}")
            return False
        finally:
            loop.close()
    
    async def _async_send_webhook(self, webhook_data: Dict[str, Any]) -> bool:
        """Actually send the webhook asynchronously"""
        update_id = webhook_data.get('update_id', 'unknown')
        message_type = webhook_data.get('message_type', 'unknown')
        update_size = len(json.dumps(webhook_data).encode('utf-8'))
        
        logger.info(
            f"Processing webhook {update_id} via queue: {message_type}, размер: {update_size / 1024:.2f} KB"
        )
        
        # Retry logic
        for attempt in range(self.max_retries):
            try:
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=self.webhook_timeout),
                    connector=aiohttp.TCPConnector(force_close=True)
                ) as session:
                    async with session.post(
                        self.target_webhook_url,
                        json=webhook_data.get('update_dict', {}),
                        headers=self.headers
                    ) as response:

                        if response.status != 200:
                            logger.error(
                                f"Webhook ошибка {response.status} для update {update_id}: "
                                f"{mask_token_in_url(await response.text())}"
                            )
                            if attempt < self.max_retries - 1:
                                # Wait before retrying (exponential backoff)
                                await asyncio.sleep(2 ** attempt)
                                continue
                            else:
                                return False

                        logger.info(f"Webhook успешно отправлен для update {update_id}")
                        return True
                        
            except asyncio.TimeoutError:
                logger.error(f"Таймаут при отправке update {update_id}, попытка {attempt + 1}/{self.max_retries}")
                if attempt < self.max_retries - 1:
                    await asyncio.sleep(2 ** attempt)
                    continue
                return False
            except Exception as e:
                logger.error(f"Ошибка пересылки update {update_id}: {mask_token_in_url(str(e))}", exc_info=True)
                if attempt < self.max_retries - 1:
                    await asyncio.sleep(2 ** attempt)
                    continue
                return False
        
        return False
    
    def add_webhook(self, webhook_data: Dict[str, Any]) -> bool:
        """Add webhook data to the queue for processing"""
        try:
            # Put webhook data in queue (non-blocking)
            self.queue.put_nowait(webhook_data)
            return True
        except Full:
            # Queue is full, log error and return False
            logger.error("Webhook queue is full, dropping update")
            return False
        except Exception as e:
            # Handle any other exception when adding to queue
            logger.error(f"Error adding webhook to queue: {str(e)}", exc_info=True)
            return False
    
    def get_queue_size(self) -> int:
        """Get current size of the queue"""
        return self.queue.qsize()