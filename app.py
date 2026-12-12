from __future__ import annotations

import streamlit as st
from core.engine import IKRLSApp

st.set_page_config(page_title="IKRLS | Knowledge Retrieval", page_icon="📚", layout="wide")

@st.cache_resource
def get_engine():
    return IKRLSApp()

engine = get_engine()

st.title("📚 IKRLS")
st.caption("Intelligent Multi-Modal Knowledge Retrieval and Learning System")

with st.sidebar:
    st.header("1. Knowledge Base")
    files = st.file_uploader(
        "Upload PDFs, DOCX, TXT or images",
        type=["pdf", "docx", "txt", "png", "jpg", "jpeg"],
        accept_multiple_files=True,
    )
    if st.button("Process & Index", type="primary", use_container_width=True):
        if not files:
            st.warning("Please upload at least one file.")
        else:
            with st.spinner("Extracting, chunking and indexing..."):
                results = engine.ingest_files(files)
            for r in results:
                if r["status"] == "ok":
                    st.success(f"{r['name']}: {r['chunks']} chunks")
                else:
                    st.error(f"{r['name']}: {r['error']}")

    st.divider()
    st.metric("Documents", len(engine.documents))
    st.metric("Indexed chunks", len(engine.chunks))

    if engine.documents and st.button("Clear knowledge base", use_container_width=True):
        engine.clear()
        st.rerun()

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
        q = st.text_input("Ask a question", placeholder="What is the main idea of this material?")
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
        st.subheader("Semantic Search")
        q = st.text_input("Search your knowledge base", key="search_q")
        if st.button("Search", key="search_btn") and q.strip():
            results = engine.search(q, k=8)
            for i, r in enumerate(results, 1):
                st.markdown(f"**{i}. {r['source']} — relevance {r['score']:.3f}**")
                st.write(r["text"])
                st.divider()

    with tab_learning:
        doc = st.selectbox("Select document", list(engine.documents.keys()))
        mode = st.selectbox("Tool", ["Summary", "Topics", "Quiz"])
        if st.button("Run learning tool"):
            text = engine.documents[doc]["text"]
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
            st.info("Upload at least two documents to compare them.")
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
