"""Local HTTP API for the React frontend.

A thin layer: each route validates input and calls the same service functions the Streamlit pages
call. No business logic lives here. Bound to 127.0.0.1 only.
"""
