# Enterprise-Multi-Agent-Customer-Support-Systems



conda create -n projet python=3.11 -y

conda activate project 

pip install -r requirements.txt  

## Project Overview

Enterprise Multi-Agent Customer Support is an AI support console where customers can ask about orders, policies and refunds. LangGraph coordinates the workflow, Gemini writes the replies, and policy documents are searched using Pinecone. Refunds need human approval, and an execution trace shows what the agents did.

## Tech stack:  
Python, FastAPI, LangGraph, Gemini, Pinecone, NeMo Guardrails, PostgreSQL, Render 