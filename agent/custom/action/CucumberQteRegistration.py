"""Loaded by the existing Windows Agent registration module."""

from maa.agent.agent_server import AgentServer

from agent.custom.action.CucumberQteTest import CucumberQteBattle


@AgentServer.custom_action("CucumberQteBattle")
class CucumberQteBattle_Cls(CucumberQteBattle):
    pass
