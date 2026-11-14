"""The same agent with a tool of your own. Run: python agent.py"""

from adk import Agent


def word_count(text: str) -> int:
    """Count the words in a text."""
    return len(text.split())


agent = Agent.from_file("agent.toml", tools=[word_count])
print(agent.run("How many words are in: one small file is enough?").output)
