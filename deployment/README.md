# IKRLS public learning demo

The existing Streamlit learning interface demonstrates the existing IKRLS retrieval engine, summaries, topics, quizzes and comparisons using two included educational notes. It does not expose the full React UI, shared chat history, file uploads, OCR, or mutable document storage to anonymous visitors. Local application on main remains unchanged.

Build using `docker build -f Dockerfile.demo -t ikrls-demo .` and run using `docker run --rm -p 10000:10000 ikrls-demo`. Verify all learning tabs at http://localhost:10000. Render plan is Free only, with no provider keys or persistent volume. First Docker build and public UI verification remain necessary.
