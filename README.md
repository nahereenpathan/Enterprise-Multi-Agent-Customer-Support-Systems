# Enterprise-Multi-Agent-Customer-Support-Systems



conda create -n projet python=3.11 -y

conda activate project 

pip install -r requirements.txt  

## Project Overview

Enterprise Multi-Agent Customer Support is an AI support console where customers can ask about orders, policies and refunds. LangGraph coordinates the workflow, Gemini writes the replies, and policy documents are searched using Pinecone. Refunds need human approval, and an execution trace shows what the agents did.

## Tech stack:  
Python, FastAPI, LangGraph, Gemini, Pinecone, NeMo Guardrails, PostgreSQL, Render 

## Architecture 
<img width="1276" height="906" alt="image" src="https://github.com/user-attachments/assets/8dd651a9-54a4-43b0-b398-4f11045e04a1" />

## Live demo:
https://enterprise-multi-agent-customer-support.onrender.com
