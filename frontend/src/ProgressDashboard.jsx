import React, { useEffect, useState } from "react";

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

export default function ProgressDashboard() {
  const [overview, setOverview] = useState(null);
  const [quizStats, setQuizStats] = useState(null);
  const [recs, setRecs] = useState(null);
  const [activities, setActivities] = useState([]);
  const [topics, setTopics] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadAll = async () => {
    setLoading(true);
    setError("");
    try {
      const [ov, qz, rc, ac, tp] = await Promise.all([
        apiJson("/api/progress/overview"),
        apiJson("/api/progress/quizzes"),
        apiJson("/api/progress/recommendations"),
        apiJson("/api/progress/activity?limit=15"),
        apiJson("/api/progress/topics"),
      ]);
      setOverview(ov);
      setQuizStats(qz);
      setRecs(rc);
      setActivities(ac.activities || []);
      setTopics(tp.topics || []);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  const updateStatus = async (topicId, status) => {
    setError("");
    try {
      await apiJson(`/api/progress/topics/${topicId}`, {
        method: "PUT",
        body: JSON.stringify({ status }),
      });
      await loadAll();
    } catch (e) {
      setError(e.message);
    }
  };

  const decideRec = async (topicId, kind, decision) => {
    setError("");
    try {
      await apiJson("/api/progress/recommendations/decide", {
        method: "POST",
        body: JSON.stringify({ topic_id: topicId, kind, decision }),
      });
      await loadAll();
    } catch (e) {
      setError(e.message);
    }
  };

  if (loading) return <p style={{ opacity: 0.75 }}>Loading learning progress...</p>;
  if (error) return <div style={{ color: "#ef4444" }}>Error: {error}</div>;
  if (!overview) return null;

  return (
    <div style={{ display: "grid", gap: 20 }}>
      <section style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 10 }}>
        {[
          ["Overall Progress", `${overview.overall_completion_percent}%`],
          ["Completed", overview.completed_topics],
          ["In Progress", overview.in_progress_topics],
          ["Pending", overview.pending_topics],
          ["Quiz Avg", quizStats?.total_attempts ? `${quizStats.average_score}%` : "—"],
        ].map(([label, val]) => (
          <div key={label} style={{ border: "1px solid currentColor", borderRadius: 8, padding: 12 }}>
            <div style={{ fontSize: 12, opacity: 0.75 }}>{label}</div>
            <div style={{ fontSize: 22, fontWeight: 700 }}>{val}</div>
          </div>
        ))}
      </section>

      <section>
        <h3>Subject Progress</h3>
        {overview.subjects.length === 0 ? (
          <p style={{ opacity: 0.7 }}>No subjects yet. Extract a syllabus in My Syllabus to start tracking progress.</p>
        ) : (
          <div style={{ display: "grid", gap: 8 }}>
            {overview.subjects.map((s) => (
              <div key={s.subject_id} style={{ border: "1px solid currentColor", borderRadius: 6, padding: 10 }}>
                <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
                  <strong>{s.subject_name}</strong>
                  <span>{s.completion_percent}% ({s.completed}/{s.total})</span>
                </div>
                <progress value={s.completion_percent} max="100" style={{ width: "100%" }} />
              </div>
            ))}
          </div>
        )}
      </section>

      {recs?.completion_recommendations?.length > 0 && (
        <section>
          <h3>Suggested Completions (Confirmation Required)</h3>
          {recs.completion_recommendations.map((r) => (
            <div key={r.id} style={{ border: "1px solid currentColor", borderRadius: 6, padding: 10, marginBottom: 8 }}>
              <strong>{r.topic_name}</strong> — <span>{r.reason}</span>
              <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
                <button type="button" onClick={() => decideRec(r.topic_id, "completion", "accepted")}>
                  Confirm Completed
                </button>
                <button type="button" onClick={() => decideRec(r.topic_id, "completion", "rejected")}>
                  Dismiss
                </button>
              </div>
            </div>
          ))}
        </section>
      )}

      <section>
        <h3>Recommended Next Steps</h3>
        {!recs?.study_recommendations?.length ? (
          <p style={{ opacity: 0.7 }}>No pending recommendations right now.</p>
        ) : (
          <div style={{ display: "grid", gap: 8 }}>
            {recs.study_recommendations.map((r) => (
              <div key={r.id} style={{ border: "1px solid currentColor", borderRadius: 6, padding: 10 }}>
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <strong>{r.topic_name} ({r.subject_name})</strong>
                  <small>Priority: {r.priority}</small>
                </div>
                <p style={{ margin: "4px 0" }}>{r.reason}</p>
                <div style={{ fontSize: 12, opacity: 0.8 }}>Next action: {r.next_action}</div>
                <button type="button" style={{ marginTop: 6 }} onClick={() => decideRec(r.topic_id, "study", "rejected")}>
                  Dismiss
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      <section>
        <h3>Topic Status Controls</h3>
        {topics.length === 0 ? (
          <p style={{ opacity: 0.7 }}>No topics available.</p>
        ) : (
          <div style={{ display: "grid", gap: 6 }}>
            {topics.map((t) => (
              <div key={t.topic_id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                <span>{t.topic_name}</span>
                <select value={t.status} onChange={(e) => updateStatus(t.topic_id, e.target.value)}>
                  <option value="not_started">Not Started</option>
                  <option value="in_progress">In Progress</option>
                  <option value="completed">Completed</option>
                </select>
              </div>
            ))}
          </div>
        )}
      </section>

      <section>
        <h3>Quiz Analytics</h3>
        {!quizStats?.total_attempts ? (
          <p style={{ opacity: 0.7 }}>No quiz attempts recorded yet.</p>
        ) : (
          <p>
            Attempts: {quizStats.total_attempts} | Questions: {quizStats.total_questions_answered} | Best: {quizStats.best_score}% | Latest: {quizStats.latest_score}% | Weak topics: {quizStats.weak_topics.length}
          </p>
        )}
      </section>

      <section>
        <h3>Recent Activity</h3>
        {activities.length === 0 ? (
          <p style={{ opacity: 0.7 }}>No recent activity recorded.</p>
        ) : (
          <ul style={{ paddingLeft: 18 }}>
            {activities.map((a) => (
              <li key={a.id}>
                <code>{a.activity_type}</code> — <small>{a.created_at}</small>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
