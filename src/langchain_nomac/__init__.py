"""
A macOS sandbox for LangChain Deep Agents: a NoMac Mac (a cloud Mac with Xcode, billed per minute) as the agent's
shell and files. Start the Mac with the nomac SDK, hand it to NoMacSandbox, and stop it when the agent is done.
"""

from .sandbox import NoMacSandbox

__all__ = ["NoMacSandbox"]
__version__ = "0.1.0"
