from __future__ import annotations

import streamlit as st
from demo_data import prepare
import tempfile
from pathlib import Path

st.set_page_config(page_title="IKRLS | Knowledge Retrieval", page_icon="📚", layout="wide")

@st.cache_resource
def get_engine():
    directory = tempfile.TemporaryDirectory(prefix='ikrls-demo-')
    return directory, prepare(Path(directory.name) / 'sample.sqlite')

_, engine = get_engine()

st.title("📚 IKRLS")
st.caption("Intelligent Multi-Modal Knowledge Retrieval and Learning System")

st.info("Public sample-only demonstration using the existing IKRLS learning engine. Uploads, shared chats, document deletion, and private storage are disabled. Use the React app locally for the full experience.")
with st.sidebar:
    st.header("Sample knowledge base")
    st.metric("Documents", len(engine.documents))
    st.metric("Indexed chunks", len(engine.chunks))
    st.caption("Only two included learning notes are indexed.")

if not engine.documents:
    st.info("Upload study material or research documents from the sidebar to begin.")
    a, b, c, d = st.columns(4)
    for col, title, desc in [
        (a, "🔎 Retrieval", "Find relevant passages from uploaded sources."),
        (b, "💬 QA", "Ask source-grounded questions."),
        (c, "📝 Learning", "Summaries, topics and quizzes."),
        (d, "📑 Compare", "Compare two research documents."),
    ]:
        col.subheader(title)
        col.write(desc)
else:
    tab_qa, tab_search, tab_learning, tab_compare, tab_docs = st.tabs(
        ["💬 Ask", "🔎 Search", "🧠 Learning Tools", "📑 Compare Papers", "📄 Documents"]
    )

    with tab_qa:
        st.subheader("Question Answering")
        q = st.text_input("Ask a question", placeholder="How does supervised learning work?", max_chars=500)
        k = st.slider("Number of retrieved passages", 2, 8, 4)
        if st.button("Generate Answer", type="primary") and q.strip():
            with st.spinner("Retrieving evidence and generating an answer..."):
                result = engine.answer(q, k=k)
            st.markdown("### Answer")
            st.write(result["answer"])
            st.markdown("### Retrieved Sources")
            if not result["sources"]:
                st.warning("No relevant passage was found.")
            for i, src in enumerate(result["sources"], 1):
                with st.expander(f"Source {i}: {src['source']} | score {src['score']:.3f}"):
                    st.write(src["text"])

    with tab_search:
        st.subheader("Evidence Search")
        q = st.text_input("Search your knowledge base", key="search_q", max_chars=500)
        if st.button("Search", key="search_btn") and q.strip():
            results = engine.search(q, k=8)
            for i, r in enumerate(results, 1):
                st.markdown(f"**{i}. {r['source']} — relevance {r['score']:.3f}**")
                st.write(r["text"])
                st.divider()

    with tab_learning:
        docs = st.multiselect("Select document(s)", list(engine.documents.keys()), default=list(engine.documents.keys()))
        mode = st.selectbox("Tool", ["Summary", "Topics", "Quiz"])
        if st.button("Run learning tool") and docs:
            text = "\n\n".join(engine.documents[doc]["text"] for doc in docs)
            if mode == "Summary":
                st.markdown("### Summary")
                st.write(engine.summarize(text))
            elif mode == "Topics":
                st.markdown("### Key Topics")
                topics = engine.extract_topics(text)
                for t in topics:
                    st.write(f"• {t}")
            else:
                st.markdown("### Quiz")
                for i, item in enumerate(engine.generate_quiz(text), 1):
                    st.markdown(f"**Q{i}. {item['question']}**")
                    st.write(f"Answer: {item['answer']}")

    with tab_compare:
        names = list(engine.documents.keys())
        if len(names) < 2:
            st.info("Two sample documents are required for comparison.")
        else:
            left = st.selectbox("Document A", names, index=0)
            right = st.selectbox("Document B", names, index=1 if len(names) > 1 else 0)
            if st.button("Compare Documents") and left != right:
                result = engine.compare(left, right)
                st.metric("Similarity", f"{result['similarity'] * 100:.1f}%")
                c1, c2 = st.columns(2)
                with c1:
                    st.markdown("### Document A keywords")
                    st.write(", ".join(result["keywords_a"]))
                with c2:
                    st.markdown("### Document B keywords")
                    st.write(", ".join(result["keywords_b"]))
                st.markdown("### Shared topics")
                st.write(", ".join(result["shared_topics"]) or "No strong shared topics detected.")

    with tab_docs:
        for name, info in engine.documents.items():
            with st.expander(f"{name} — {info['pages']} page(s) / {len(info['text'].split())} words"):
                st.write(info["text"][:8000])
