"""Conversation agent that streams Claude's reply from the add-on into Assist."""

from __future__ import annotations

import codecs
import logging
from collections.abc import AsyncGenerator
from typing import Literal

import aiohttp
from homeassistant.components import conversation
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ClaudeVoiceConfigEntry
from .api import ClaudeVoiceError
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ClaudeVoiceConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the conversation entity."""
    async_add_entities([ClaudeVoiceEntity(entry)])


class ClaudeVoiceEntity(conversation.ConversationEntity):
    """Claude Code as an Assist conversation agent."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supports_streaming = True
    # Lets the pipeline's "prefer handling commands locally" answer simple orders without Claude.
    _attr_supported_features = conversation.ConversationEntityFeature.CONTROL

    def __init__(self, entry: ClaudeVoiceConfigEntry) -> None:
        """Initialize the entity."""
        self._entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Claude Voice",
            manufacturer="Anthropic",
            model="Claude Code",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        """Claude understands any language."""
        return MATCH_ALL

    async def _async_handle_message(
        self, user_input: conversation.ConversationInput, chat_log: conversation.ChatLog
    ) -> conversation.ConversationResult:
        """Stream the add-on's reply into the chat log as it arrives."""
        payload = {
            "text": user_input.text,
            "conversation_id": chat_log.conversation_id,
            "device_id": user_input.device_id,
            "language": user_input.language,
            "extra_system_prompt": user_input.extra_system_prompt,
        }
        try:
            response = await self._entry.runtime_data.converse(payload)
        except ClaudeVoiceError as err:
            return _error(user_input, chat_log, str(err))
        async for _ in chat_log.async_add_delta_content_stream(self.entity_id, _deltas(response)):
            pass
        return conversation.async_get_result_from_chat_log(user_input, chat_log)


async def _deltas(response: aiohttp.ClientResponse) -> AsyncGenerator[conversation.AssistantContentDeltaDict]:
    """Reply text as chat-log deltas; a chunk may end inside a multi-byte character."""
    yield {"role": "assistant"}
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    try:
        async for raw in response.content.iter_any():
            if text := decoder.decode(raw):
                yield {"content": text}
        if text := decoder.decode(b"", final=True):
            yield {"content": text}
    except (aiohttp.ClientError, TimeoutError) as err:
        _LOGGER.warning("Reply from the Claude Voice add-on was cut off: %s", err)
    finally:
        response.release()


def _error(
    user_input: conversation.ConversationInput, chat_log: conversation.ChatLog, message: str
) -> conversation.ConversationResult:
    """Speak the error, and keep it in the chat log."""
    chat_log.async_add_assistant_content_without_tools(
        conversation.AssistantContent(agent_id=user_input.agent_id, content=message)
    )
    response = intent.IntentResponse(language=user_input.language)
    response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, message)
    return conversation.ConversationResult(response=response, conversation_id=chat_log.conversation_id)
