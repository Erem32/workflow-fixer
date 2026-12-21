"""Every choice about the model, in one place. All but the limits are part of a question's key."""

# An exact, stable model name. Never one ending in `-latest`: Google swaps the model behind it.
MODEL = "gemini-3.8-flash"
THINKING_LEVEL = "low"  # the answers are short, so little thinking is enough
MAX_OUTPUT_TOKENS = 4000  # includes the model's thinking, so it must not be too small

# One question may take this long. Three tries must fit into one repair job, see bot/worker.py.
TIMEOUT_SECONDS = 60  # on 2026-12-20, even a one-word answer took 18 s

# New calls one LLMClient may make. A brake if a mistake in our code asks again and again.
MAX_NEW_CALLS = 6
