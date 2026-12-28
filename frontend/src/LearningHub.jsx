import React, { useEffect, useState } from "react";
import ProgressDashboard from "./ProgressDashboard";
import NotificationSettings from "./NotificationSettings";

const MATERIAL_OPTIONS = [
  ["detailed_notes", "Detailed Notes"],
  ["simple_explanation", "Simple Explanation"],
  ["quick_revision", "Quick Revision"],
  ["exam_answers", "Exam Answers"],
  ["important_questions", "Important Questions"],
  ["flashcards", "Flashcards"],
  ["glossary", "Glossary"],
  ["formula_sheet", "Formula Sheet"],
  ["revision_guide", "Revision Guide"],
];

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

export default function LearningHub({ onClose }) {
  const [tab, setTab] = useState("syllabus");
  const [me, setMe] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Auth state
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");

  // Syllabus state
  const [syllabi, setSyllabi] = useState([]);
  const [activeSyl, setActiveSyl] = useState(null);
  const [sylTitle, setSylTitle] = useState("");
  const [sylText, setSylText] = useState("");

  // Topic learning state
  const [activeTopic, setActiveTopic] = useState(null);
  const [question, setQuestion] = useState("");
  const [qaResult, setQaResult] = useState(null);
  const [matType, setMatType] = useState("detailed_notes");
  const [materials, setMaterials] = useState([]);
  const [quizzes, setQuizzes] = useState([]);
  const [activeQuiz, setActiveQuiz] = useState(null);
  const [answers, setAnswers] = useState({});
  const [quizResult, setQuizResult] = useState(null);

  const loadContext = async () => {
    try {
      const ctx = await apiJson("/api/auth/me");
      setMe(ctx);
      const list = await apiJson("/api/syllabi");
      setSyllabi(list.syllabi || []);
    } catch (e) {
      setError(e.message);
    }
  };

  useEffect(() => {
    loadContext();
  }, []);

  const run = async (fn) => {
    setError("");
    setNotice("");
    try {
      await fn();
    } catch (e) {
      setError(e.message);
    }
  };

  const handleRegister = () =>
    run(async () => {
      const res = await apiJson("/api/auth/register", {
        method: "POST",
        body: JSON.stringify({ email, password, display_name: displayName }),
      });
      await apiJson("/api/auth/verify-email", {
        method: "POST",
        body: JSON.stringify({ token: res.verification_token }),
      });
      setNotice("Account registered and verified. You can now sign in.");
    });

  const handleLogin = () =>
    run(async () => {
      await apiJson("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      setNotice("Signed in.");
      await loadContext();
    });

  const handleLogout = () =>
    run(async () => {
      await apiJson("/api/auth/logout", { method: "POST" });
      setNotice("Signed out.");
      await loadContext();
    });

  const handleMigrate = () =>
    run(async () => {
      const res = await apiJson("/api/workspaces/migrate-guest", {
        method: "POST",
        body: JSON.stringify({}),
      });
      setNotice(res.already_migrated ? "Guest workspace was already migrated." : "Guest workspace migrated successfully.");
      await loadContext();
    });

  const handleExtractSyllabus = () =>
    run(async () => {
      const created = await apiJson("/api/syllabi/extract", {
        method: "POST",
        body: JSON.stringify({ title: sylTitle || "My Syllabus", text: sylText }),
      });
      setActiveSyl(created);
      setSylText("");
      setNotice("Syllabus extracted as draft. Review and confirm it below.");
      await loadContext();
    });

  const handleConfirmSyllabus = (id) =>
    run(async () => {
      const confirmed = await apiJson(`/api/syllabi/${id}/confirm`, { method: "POST" });
      setActiveSyl(confirmed);
      setNotice("Syllabus confirmed.");
      await loadContext();
    });

  const openSyllabus = (id) =>
    run(async () => {
      const syl = await apiJson(`/api/syllabi/${id}`);
      setActiveSyl(syl);
    });

  const selectTopic = (topic) =>
    run(async () => {
      setActiveTopic(topic);
      setQaResult(null);
      setActiveQuiz(null);
      setQuizResult(null);
      setTab("topic");
      const [mRes, qRes] = await Promise.all([
        apiJson(`/api/topics/${topic.id}/materials`),
        apiJson(`/api/topics/${topic.id}/quizzes`),
      ]);
      setMaterials(mRes.materials || []);
      setQuizzes(qRes.quizzes || []);
    });

  const handleAskTopic = () =>
    run(async () => {
      const res = await apiJson(`/api/topics/${activeTopic.id}/ask`, {
        method: "POST",
        body: JSON.stringify({ question }),
      });
      setQaResult(res);
    });

  const handleGenerateMaterial = () =>
    run(async () => {
      await apiJson(`/api/topics/${activeTopic.id}/materials`, {
        method: "POST",
        body: JSON.stringify({ material_type: matType }),
      });
      const mRes = await apiJson(`/api/topics/${activeTopic.id}/materials`);
      setMaterials(mRes.materials || []);
      setNotice("Study material saved.");
    });

  const handleGenerateQuiz = () =>
    run(async () => {
      const qz = await apiJson(`/api/topics/${activeTopic.id}/quizzes`, {
        method: "POST",
        body: JSON.stringify({ question_count: 5, difficulty: "medium" }),
      });
      setActiveQuiz(qz);
      setAnswers({});
      setQuizResult(null);
      const qRes = await apiJson(`/api/topics/${activeTopic.id}/quizzes`);
      setQuizzes(qRes.quizzes || []);
    });

  const handleSubmitQuiz = () =>
    run(async () => {
      const res = await apiJson(`/api/quizzes/${activeQuiz.id}/submit`, {
        method: "POST",
        body: JSON.stringify({ answers }),
      });
      setQuizResult(res);
      setNotice(`Quiz graded: ${res.score_percent}% (${res.correct_count}/${res.total_questions})`);
    });

  return (
    <div style={{ padding: 20, maxWidth: 960, margin: "0 auto", color: "inherit" }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
        <h2 style={{ margin: 0 }}>IKRLS 2.0 Learning Hub</h2>
        {onClose && (
          <button type="button" onClick={onClose}>
            Back to Workspace
          </button>
        )}
      </div>

      <div style={{ display: "flex", gap: 8, marginBottom: 16, flexWrap: "wrap" }}>
        {["progress", "syllabus", "topic", "reminders", "account"].map((t) => (
          <button
            key={t}
            type="button"
            onClick={() => setTab(t)}
            style={{ fontWeight: tab === t ? 700 : 400, padding: "6px 12px" }}
          >
            {t === "progress" ? "My Progress" : t === "syllabus" ? "My Syllabus" : t === "topic" ? "Topic Learning" : t === "reminders" ? "Reminders" : "Account & Migration"}
          </button>
        ))}
        <span style={{ marginLeft: "auto", opacity: 0.75, fontSize: 13 }}>
          {me?.owner_type === "user" ? `Signed in: ${me.email}` : "Guest Workspace"}
        </span>
      </div>

      {error && <div style={{ color: "#ef4444", marginBottom: 12 }}>{error}</div>}
      {notice && <div style={{ color: "#10b981", marginBottom: 12 }}>{notice}</div>}

      {tab === "progress" && <ProgressDashboard />}
      {tab === "reminders" && <NotificationSettings />}

      {tab === "account" && (
        <section style={{ display: "grid", gap: 10, maxWidth: 420 }}>
          {me?.owner_type === "user" ? (
            <>
              <p>Active user workspace: <code>{me.workspace_id}</code></p>
              <button type="button" onClick={handleMigrate}>Migrate Guest Workspace</button>
              <button type="button" onClick={handleLogout}>Sign Out</button>
            </>
          ) : (
            <>
              <input placeholder="Display name" value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
              <input placeholder="Email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
              <input placeholder="Password (min 8 chars)" type="password" value={password} onChange={(e) => setPassword(e.target.value)} />
              <div style={{ display: "flex", gap: 8 }}>
                <button type="button" onClick={handleRegister}>Register</button>
                <button type="button" onClick={handleLogin}>Sign In</button>
              </div>
            </>
          )}
        </section>
      )}

      {tab === "syllabus" && (
        <section style={{ display: "grid", gap: 16 }}>
          <div style={{ display: "grid", gap: 8 }}>
            <input placeholder="Syllabus Title" value={sylTitle} onChange={(e) => setSylTitle(e.target.value)} />
            <textarea
              rows={5}
              placeholder={"Subject: Machine Learning\nUnit 1: Supervised Learning\n- Linear Regression\n- Decision Trees"}
              value={sylText}
              onChange={(e) => setSylText(e.target.value)}
            />
            <button type="button" onClick={handleExtractSyllabus} disabled={!sylText.trim()}>
              Extract Syllabus Draft
            </button>
          </div>

          <div>
            <h3>Saved Syllabi</h3>
            {syllabi.length === 0 ? (
              <p style={{ opacity: 0.7 }}>No syllabi yet.</p>
            ) : (
              <ul style={{ listStyle: "none", padding: 0, display: "grid", gap: 6 }}>
                {syllabi.map((s) => (
                  <li key={s.id} style={{ display: "flex", gap: 8, alignItems: "center" }}>
                    <button type="button" onClick={() => openSyllabus(s.id)}>{s.title}</button>
                    <span style={{ fontSize: 12, opacity: 0.75 }}>({s.status}, conf {s.confidence})</span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {activeSyl && (
            <div style={{ border: "1px solid currentColor", padding: 12, borderRadius: 8 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <strong>{activeSyl.title} [{activeSyl.status}]</strong>
                {activeSyl.status !== "confirmed" && (
                  <button type="button" onClick={() => handleConfirmSyllabus(activeSyl.id)}>
                    Confirm Syllabus
                  </button>
                )}
              </div>
              {activeSyl.subjects?.map((sub) => (
                <div key={sub.id} style={{ marginTop: 10 }}>
                  <div><strong>{sub.name}</strong></div>
                  {sub.topics?.map((t) => (
                    <button key={t.id} type="button" style={{ margin: "4px 6px 0 0" }} onClick={() => selectTopic(t)}>
                      {t.name}
                    </button>
                  ))}
                  {sub.units?.map((u) => (
                    <div key={u.id} style={{ marginLeft: 14, marginTop: 6 }}>
                      <em>{u.name}</em>
                      <div>
                        {u.topics?.map((t) => (
                          <button key={t.id} type="button" style={{ margin: "4px 6px 0 0" }} onClick={() => selectTopic(t)}>
                            {t.name}
                          </button>
                        ))}
                      </div>
                      {u.chapters?.map((c) => (
                        <div key={c.id} style={{ marginLeft: 14, marginTop: 4 }}>
                          <small>{c.name}</small>
                          <div>
                            {c.topics?.map((t) => (
                              <button key={t.id} type="button" style={{ margin: "4px 6px 0 0" }} onClick={() => selectTopic(t)}>
                                {t.name}
                              </button>
                            ))}
                          </div>
                        </div>
                      ))}
                    </div>
                  ))}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {tab === "topic" && (
        <section style={{ display: "grid", gap: 16 }}>
          {!activeTopic ? (
            <p style={{ opacity: 0.75 }}>Select a topic from My Syllabus to start learning.</p>
          ) : (
            <>
              <h3>Topic: {activeTopic.name}</h3>
              <div style={{ display: "flex", gap: 8 }}>
                <input
                  style={{ flex: 1 }}
                  placeholder="Ask a question about this topic..."
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                />
                <button type="button" onClick={handleAskTopic} disabled={!question.trim()}>Ask</button>
              </div>
              {qaResult && (
                <div style={{ border: "1px solid currentColor", padding: 10, borderRadius: 6 }}>
                  <small>Classification: {qaResult.classification}</small>
                  <pre style={{ whiteSpace: "pre-wrap", fontFamily: "inherit" }}>{qaResult.answer}</pre>
                </div>
              )}

              <div>
                <h4>Study Materials</h4>
                <div style={{ display: "flex", gap: 8, marginBottom: 8 }}>
                  <select value={matType} onChange={(e) => setMatType(e.target.value)}>
                    {MATERIAL_OPTIONS.map(([val, label]) => (
                      <option key={val} value={val}>{label}</option>
                    ))}
                  </select>
                  <button type="button" onClick={handleGenerateMaterial}>Generate & Save</button>
                </div>
                {materials.map((m) => (
                  <div key={m.id} style={{ border: "1px solid currentColor", padding: 8, marginBottom: 6, borderRadius: 6 }}>
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <strong>{m.title}</strong>
                      <a href={`/api/materials/${m.id}/download`} target="_blank" rel="noreferrer">Download PDF</a>
                    </div>
                    <small>Classification: {m.classification}</small>
                  </div>
                ))}
              </div>

              <div>
                <h4>Practice Quizzes</h4>
                <button type="button" onClick={handleGenerateQuiz}>Generate 5-Question Quiz</button>
                {activeQuiz && (
                  <div style={{ marginTop: 10, display: "grid", gap: 10 }}>
                    {activeQuiz.questions.map((q) => (
                      <div key={q.id} style={{ border: "1px solid currentColor", padding: 8, borderRadius: 6 }}>
                        <p style={{ margin: "0 0 6px" }}>{q.prompt}</p>
                        {q.options.map((opt, idx) => (
                          <label key={idx} style={{ display: "block", cursor: "pointer" }}>
                            <input
                              type="radio"
                              name={q.id}
                              checked={answers[q.id] === idx}
                              onChange={() => setAnswers((prev) => ({ ...prev, [q.id]: idx }))}
                            />{" "}
                            {opt}
                          </label>
                        ))}
                      </div>
                    ))}
                    <button type="button" onClick={handleSubmitQuiz}>Submit Quiz</button>
                  </div>
                )}
                {quizResult && (
                  <div style={{ marginTop: 8 }}>
                    <strong>Score: {quizResult.score_percent}% ({quizResult.correct_count}/{quizResult.total_questions})</strong>
                  </div>
                )}
                {quizzes.length > 0 && !activeQuiz && (
                  <ul style={{ paddingLeft: 18 }}>
                    {quizzes.map((qz) => (
                      <li key={qz.id}>{qz.title} ({qz.question_count} questions)</li>
                    ))}
                  </ul>
                )}
              </div>
            </>
          )}
        </section>
      )}
    </div>
  );
}
