"""Constants for Claude Voice."""

DOMAIN = "claude_voice"
CONF_API_KEY = "api_key"

# The add-on ends every reply within its reply_timeout option (at most 120 s);
# this only catches an add-on that stopped answering.
READ_TIMEOUT = 150
