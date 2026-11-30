# Shared in-memory state between the outbound router and the pipecat handler.
# Avoids circular imports while letting both modules read/write the same data.

# call_sid → raw mulaw 8 kHz bytes for the pre-generated opening greeting
greeting_audio: dict[str, bytes] = {}
