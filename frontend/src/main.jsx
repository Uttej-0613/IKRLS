import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  BookOpen, Home, MessageSquare, Files, Brain, Sparkles, Plus, Search, Sun, Moon,
  PanelLeftClose, PanelLeftOpen, Pin, Archive, Trash2, Send, Paperclip, Copy, Check,
  Columns, FileText, Menu, X, Edit3, StickyNote, Calendar, Layers, HelpCircle
} from 'lucide-react';
import './styles.css';

const API = import.meta.env.VITE_API_URL || '';

async function api(path, options = {}) {
  const r = await fetch(`${API}${path}`, options);
  const data = await r.json();
  if (!r.ok) throw new Error(data.detail || 'Request failed');
  return data;
}

const LEARNING_MODES = [
  'Detailed Learning',
  'Simple Explanation',
  'Exam Preparation',
  'Quick Revision',
  'Step-by-Step Learning',
  'Compare Concepts',
  'Example-Based Learning',
  'Doubt Clarification',
  'Teach Me',
];

const PROMPT_CARDS = [
  'Explain a difficult topic in simple terms',
  'Summarize my uploaded notes',
  'Prepare a 10-mark exam answer',
  'Compare two concepts from my documents',
  'Create a step-by-step explanation',
  'Teach me and ask a check-yourself question',
];

function App() {
  const [theme, setTheme] = useState(() => {
    const saved = localStorage.getItem('ikrls_theme');
    if (saved) return saved;
    return window.matchMedia?.('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  });
  const [page, setPage] = useState('home');
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [docs, setDocs] = useState([]);
  const [guestMode, setGuestMode] = useState(false);
  const [conversations, setConversations] = useState([]);
  const [activeConv, setActiveConv] = useState(null);
  const [chatSearch, setChatSearch] = useState('');
  const [showArchived, setShowArchived] = useState(false);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [copiedId, setCopiedId] = useState(null);

  // Split View & Document Reader
  const [viewMode, setViewMode] = useState('chat'); // 'chat' | 'split' | 'doc'
  const [previewDoc, setPreviewDoc] = useState(null);

  // Documents Library
  const [docSearch, setDocSearch] = useState('');
  const [docFilter, setDocFilter] = useState('ALL');
  const [selectedDocs, setSelectedDocs] = useState([]);

  // Study Workspace
  const [studyMode, setStudyMode] = useState('Quiz');
  const [studyDocs, setStudyDocs] = useState([]);
  const [studyResult, setStudyResult] = useState(null);
  const [quizAnswers, setQuizAnswers] = useState({});
  const [quizSubmitted, setQuizSubmitted] = useState(false);
  const [flippedCards, setFlippedCards] = useState({});
  const [notes, setNotes] = useState(() => localStorage.getItem('ikrls_notes') || '');

  // Global Search (Ctrl+K)
  const [globalOpen, setGlobalOpen] = useState(false);
  const [globalQuery, setGlobalQuery] = useState('');

  const chatEndRef = useRef(null);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('ikrls_theme', theme);
  }, [theme]);

  useEffect(() => {
    localStorage.setItem('ikrls_notes', notes);
  }, [notes]);

  useEffect(() => {
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setGlobalOpen((v) => !v);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const refreshAll = async () => {
    try {
      const [d, c] = await Promise.all([api('/api/documents'), api('/api/conversations')]);
      setDocs(d);
      setConversations(c);
    } catch (e) {
      setError(e.message);
    }
  };

  useEffect(() => {
    refreshAll();
    api('/api/health').then((health) => setGuestMode(health.guest === true)).catch(() => {});
  }, []);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [activeConv?.messages?.length]);

  const startNewChat = async (initialDocs = []) => {
    setError('');
    try {
      const conv = await api('/api/conversations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 'New Study Chat', mode: 'Detailed Learning', attached_docs: initialDocs }),
      });
      setConversations((prev) => [conv, ...prev]);
      setActiveConv(conv);
      setPage('chat');
      setMobileOpen(false);
    } catch (e) {
      setError(e.message);
    }
  };

  const openConversation = async (cid) => {
    setError('');
    try {
      const conv = await api(`/api/conversations/${cid}`);
      setActiveConv(conv);
      setPage('chat');
      setMobileOpen(false);
    } catch (e) {
      setError(e.message);
    }
  };

  const updateConv = async (cid, patch) => {
    try {
      const updated = await api(`/api/conversations/${cid}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      });
      setConversations((prev) => prev.map((c) => (c.id === cid ? updated : c)));
      if (activeConv?.id === cid) setActiveConv(updated);
    } catch (e) {
      setError(e.message);
    }
  };

  const removeConv = async (cid) => {
    try {
      await api(`/api/conversations/${cid}`, { method: 'DELETE' });
      setConversations((prev) => prev.filter((c) => c.id !== cid));
      if (activeConv?.id === cid) setActiveConv(null);
    } catch (e) {
      setError(e.message);
    }
  };

  const sendMessage = async (textOverride = null) => {
    const q = (textOverride ?? input).trim();
    if (!q || loading) return;
    setError('');
    setLoading(true);
    if (!textOverride) setInput('');
    try {
      let conv = activeConv;
      if (!conv) {
        conv = await api('/api/conversations', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: 'New Study Chat', mode: 'Detailed Learning', attached_docs: [] }),
        });
      }
      const updated = await api(`/api/conversations/${conv.id}/messages`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: q, k: 6, mode: conv.mode }),
      });
      setActiveConv(updated);
      setConversations((prev) => {
        const exists = prev.some((c) => c.id === updated.id);
        return exists ? prev.map((c) => (c.id === updated.id ? updated : c)) : [updated, ...prev];
      });
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  const uploadFiles = async (e) => {
    const files = [...(e.target.files || [])];
    if (!files.length) return;
    if (guestMode && (files.length > 3 || files.some(f => f.size > 5 * 1024 * 1024)
        || files.reduce((total, f) => total + f.size, 0) > 10 * 1024 * 1024)) {
      setError('Guest upload limit: 3 files, 5 MB each, 10 MB total.');
      e.target.value = '';
      return;
    }
    setLoading(true);
    setError('');
    try {
      const fd = new FormData();
      files.forEach((f) => fd.append('files', f));
      const res = await api('/api/upload', { method: 'POST', body: fd });
      const failed = (res.results || []).filter((r) => r.status === 'error');
      if (failed.length) setError(failed.map((f) => `${f.name}: ${f.error}`).join(' | '));
      await refreshAll();
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
      e.target.value = '';
    }
  };

  const openReader = async (docName) => {
    try {
      const content = await api(`/api/documents/${encodeURIComponent(docName)}/content`);
      setPreviewDoc(content);
      setViewMode('split');
      setPage('chat');
    } catch (e) {
      setError(e.message);
    }
  };

  const runStudyTool = async () => {
    if (!studyDocs.length) {
      setError('Select at least one document for study generation.');
      return;
    }
    setLoading(true);
    setError('');
    setQuizAnswers({});
    setQuizSubmitted(false);
    setFlippedCards({});
    try {
      const res = await api('/api/learning', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ documents: studyDocs, mode: studyMode, quiz_count: 10 }),
      });
      setStudyResult(res);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  const filteredConvs = useMemo(() => {
    return conversations.filter((c) => {
      if (Boolean(c.archived) !== showArchived) return false;
      if (chatSearch && !c.title.toLowerCase().includes(chatSearch.toLowerCase())) return false;
      return true;
    });
  }, [conversations, showArchived, chatSearch]);

  const filteredDocs = useMemo(() => {
    return docs.filter((d) => {
      if (docFilter !== 'ALL' && d.type !== docFilter) return false;
      if (docSearch && !d.name.toLowerCase().includes(docSearch.toLowerCase())) return false;
      return true;
    });
  }, [docs, docFilter, docSearch]);

  const navItems = [
    ['home', 'Home', Home],
    ['chat', 'AI Study Assistant', MessageSquare],
    ['documents', 'My Documents', Files],
    ['study', 'Study Workspace', Brain],
    ['notes', 'Smart Notes', StickyNote],
  ];

  return (
    <div className="app-shell">
      <aside className={`sidebar ${collapsed ? 'collapsed' : ''} ${mobileOpen ? 'mobile-open' : ''}`}>
        <div className="sidebar-top">
          <div className="brand">
            <div className="brand-icon"><BookOpen size={18} /></div>
            {!collapsed && (
              <div className="brand-text">
                <b>IKRLS</b>
                <span>Your learning journey</span>
              </div>
            )}
          </div>
          <button className="icon-btn" onClick={() => setCollapsed((v) => !v)} title="Toggle sidebar">
            {collapsed ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
          </button>
        </div>

        <button className="new-chat-btn" onClick={() => startNewChat([])}>
          <Plus size={16} /> {!collapsed && 'New Chat'}
        </button>

        <nav className="nav-list">
          {navItems.map(([id, label, Icon]) => (
            <button
              key={id}
              className={`nav-item ${page === id ? 'active' : ''}`}
              onClick={() => { setPage(id); setMobileOpen(false); }}
              title={label}
            >
              <Icon size={17} /> {!collapsed && label}
            </button>
          ))}
        </nav>

        {!collapsed && (
          <div className="chat-history">
            <div className="chat-history-header">
              <span>{showArchived ? 'Archived' : 'Recent Chats'}</span>
              <button className="icon-btn" onClick={() => setShowArchived((v) => !v)} title="Toggle archived">
                <Archive size={13} />
              </button>
            </div>
            <input
              type="text"
              placeholder="Search chats..."
              value={chatSearch}
              onChange={(e) => setChatSearch(e.target.value)}
              style={{ width: '100%', marginBottom: '8px' }}
            />
            {filteredConvs.map((c) => (
              <div
                key={c.id}
                className={`chat-item ${activeConv?.id === c.id && page === 'chat' ? 'active' : ''}`}
                onClick={() => openConversation(c.id)}
              >
                <span className="chat-item-title">{c.pinned ? '📌 ' : ''}{c.title}</span>
                <div style={{ display: 'flex', gap: '2px' }} onClick={(e) => e.stopPropagation()}>
                  <button className="icon-btn" onClick={() => updateConv(c.id, { pinned: !c.pinned })} title="Pin">
                    <Pin size={12} />
                  </button>
                  <button className="icon-btn" onClick={() => updateConv(c.id, { archived: !c.archived })} title="Archive">
                    <Archive size={12} />
                  </button>
                  <button className="icon-btn" onClick={() => removeConv(c.id)} title="Delete">
                    <Trash2 size={12} />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

        <div className="sidebar-bottom">
          <label className="btn-secondary" style={{ justifyContent: 'center' }}>
            <Paperclip size={15} /> {!collapsed && 'Upload Files'}
            <input
              hidden
              type="file"
              multiple
              accept=".pdf,.doc,.docx,.txt,.rtf,.odt,.ppt,.pptx,.xls,.xlsx,.csv,.png,.jpg,.jpeg,.webp,.tiff,.bmp,.md,.html,.htm,.json"
              onChange={uploadFiles}
            />
          </label>
        </div>
      </aside>

      <div className="main-area">
        <header className="topbar">
          <div className="topbar-left">
            <button className="icon-btn mobile-only" onClick={() => setMobileOpen((v) => !v)}>
              {mobileOpen ? <X size={18} /> : <Menu size={18} />}
            </button>
            <h2 className="topbar-title">
              {navItems.find((n) => n[0] === page)?.[1] || 'IKRLS'}
            </h2>
          </div>
          <div className="topbar-right">
            <button className="search-trigger" onClick={() => setGlobalOpen(true)}>
              <Search size={14} /> Search <kbd>Ctrl+K</kbd>
            </button>
            {page === 'chat' && (
              <button
                className="btn-secondary"
                onClick={() => setViewMode((m) => (m === 'chat' ? 'split' : m === 'split' ? 'doc' : 'chat'))}
                title="Toggle Document Split View"
              >
                <Columns size={15} /> {viewMode === 'chat' ? 'Split View' : viewMode === 'split' ? 'Doc Only' : 'Chat Only'}
              </button>
            )}
            <button
              className="icon-btn"
              onClick={() => setTheme((t) => (t === 'dark' ? 'light' : 'dark'))}
              title="Toggle Dark/Light Theme"
            >
              {theme === 'dark' ? <Sun size={18} /> : <Moon size={18} />}
            </button>
          </div>
        </header>

        {error && <div className="banner-err">{error}</div>}
        {guestMode && (
          <div role="note" style={{ padding: '8px 16px', color: 'var(--text-muted)', fontSize: '0.85rem' }}>
            Free guest workspace · No login required. Documents and chats expire after 30 minutes of inactivity
            or a server restart. Up to 5 documents, 5 MB per file. Avoid uploading confidential files.
          </div>
        )}

        {/* HOME / DASHBOARD */}
        {page === 'home' && (
          <div className="workspace-body">
            <div className="container">
              <div className="hero-card">
                <h1>Ready to learn something new?</h1>
                <p>
                  Your knowledge. Your AI. Your learning journey. Upload your study materials, ask
                  grounded questions, and master concepts with flashcards, summaries, and quizzes.
                </p>
                <div className="btn-row">
                  <button className="btn-primary" onClick={() => startNewChat([])}>
                    <Sparkles size={16} /> Start Learning
                  </button>
                  <label className="btn-secondary">
                    <Paperclip size={16} /> Upload Documents
                    <input
                      hidden
                      type="file"
                      multiple
                      accept=".pdf,.doc,.docx,.txt,.rtf,.odt,.ppt,.pptx,.xls,.xlsx,.csv,.png,.jpg,.jpeg,.webp,.tiff,.bmp,.md,.html,.htm,.json"
                      onChange={uploadFiles}
                    />
                  </label>
                </div>
              </div>

              <div className="stats-grid">
                <div className="stat-card"><small>Uploaded Documents</small><b>{docs.length}</b></div>
                <div className="stat-card"><small>Conversations</small><b>{conversations.length}</b></div>
                <div className="stat-card"><small>Total Indexed Words</small><b>{docs.reduce((a, d) => a + (d.words || 0), 0)}</b></div>
              </div>

              <h3>Recent Documents</h3>
              {docs.length === 0 ? (
                <p style={{ color: 'var(--text-muted)' }}>No documents yet. Upload PDFs, DOCX, PPTX, XLSX, or notes to begin.</p>
              ) : (
                <div className="grid-cards">
                  {docs.slice(0, 6).map((d) => (
                    <div className="card" key={d.name}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '8px' }}>
                        <FileText size={18} color="var(--accent)" />
                        <b style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{d.name}</b>
                      </div>
                      <small style={{ color: 'var(--text-muted)' }}>{d.type} · {d.pages} page(s) · {d.words} words</small>
                      <div className="btn-row" style={{ marginTop: '12px' }}>
                        <button className="btn-secondary" onClick={() => openReader(d.name)}>Read & Chat</button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}

        {/* AI STUDY ASSISTANT + SPLIT VIEW */}
        {page === 'chat' && (
          <div className="split-layout">
            {(viewMode === 'split' || viewMode === 'doc') && (
              <div className="split-pane reader">
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '12px' }}>
                  <b>Document Reader</b>
                  <select
                    value={previewDoc?.name || ''}
                    onChange={(e) => e.target.value && openReader(e.target.value)}
                  >
                    <option value="">Select document to preview...</option>
                    {docs.map((d) => <option key={d.name} value={d.name}>{d.name}</option>)}
                  </select>
                </div>
                {previewDoc ? (
                  <div>
                    <h4 style={{ marginTop: 0 }}>{previewDoc.name} ({previewDoc.type})</h4>
                    <p style={{ whiteSpace: 'pre-wrap', lineHeight: 1.65, fontSize: '14px', color: 'var(--text-muted)' }}>
                      {previewDoc.text}
                    </p>
                  </div>
                ) : (
                  <p style={{ color: 'var(--text-muted)' }}>Select a document above to read it side-by-side with the AI Tutor.</p>
                )}
              </div>
            )}

            {viewMode !== 'doc' && (
              <div className="split-pane">
                <div className="chips">
                  <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>Attached:</span>
                  {(activeConv?.attached_docs || []).map((name) => (
                    <span className="chip" key={name}>
                      {name}
                      <button
                        onClick={() =>
                          activeConv &&
                          updateConv(activeConv.id, {
                            attached_docs: activeConv.attached_docs.filter((x) => x !== name),
                          })
                        }
                      >
                        <X size={12} />
                      </button>
                    </span>
                  ))}
                  <select
                    value=""
                    onChange={(e) => {
                      const val = e.target.value;
                      if (!val) return;
                      if (activeConv) {
                        const next = Array.from(new Set([...(activeConv.attached_docs || []), val]));
                        updateConv(activeConv.id, { attached_docs: next });
                      } else {
                        startNewChat([val]);
                      }
                    }}
                  >
                    <option value="">+ Attach document...</option>
                    {docs.map((d) => <option key={d.name} value={d.name}>{d.name}</option>)}
                  </select>
                </div>

                <div className="chat-scroll">
                  {(!activeConv || !activeConv.messages?.length) ? (
                    <div className="container" style={{ marginTop: '24px' }}>
                      <h2 style={{ marginBottom: '6px' }}>What would you like to understand today?</h2>
                      <p style={{ color: 'var(--text-muted)', marginBottom: '18px' }}>
                        Ask a question across your attached documents, or pick a quick study prompt below.
                      </p>
                      <div className="grid-cards">
                        {PROMPT_CARDS.map((p) => (
                          <button key={p} className="card" style={{ textAlign: 'left', cursor: 'pointer', color: 'var(--text)' }} onClick={() => sendMessage(p)}>
                            <Sparkles size={15} color="var(--accent)" style={{ marginBottom: '6px' }} />
                            <div>{p}</div>
                          </button>
                        ))}
                      </div>
                    </div>
                  ) : (
                    activeConv.messages.map((m, i) => (
                      <div key={i} className={`msg-row ${m.role}`}>
                        <div className="msg-bubble">{m.text}</div>
                        {m.role === 'ai' && (
                          <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
                            <button
                              className="icon-btn"
                              onClick={() => {
                                navigator.clipboard?.writeText(m.text);
                                setCopiedId(i);
                                setTimeout(() => setCopiedId(null), 1500);
                              }}
                              title="Copy answer"
                            >
                              {copiedId === i ? <Check size={14} /> : <Copy size={14} />}
                            </button>
                            <button
                              className="icon-btn"
                              onClick={() => {
                                setNotes((prev) => `${prev}\n\n${m.text}`.trim());
                              }}
                              title="Save to Smart Notes"
                            >
                              <StickyNote size={14} />
                            </button>
                            {(m.sources || []).slice(0, 3).map((s, si) => (
                              <span key={si} className="chip" style={{ fontSize: '11px' }}>
                                {s.source} · p.{s.page || 1} ({s.content_type || 'text'})
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    ))
                  )}
                  <div ref={chatEndRef} />
                </div>

                <div className="composer">
                  <div className="composer-box">
                    <textarea
                      value={input}
                      onChange={(e) => setInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && !e.shiftKey) {
                          e.preventDefault();
                          sendMessage();
                        }
                      }}
                      placeholder="Ask anything about your study materials... (Enter to send, Shift+Enter for new line)"
                    />
                    <div className="composer-actions">
                      <select
                        value={activeConv?.mode || 'Detailed Learning'}
                        onChange={(e) => activeConv && updateConv(activeConv.id, { mode: e.target.value })}
                      >
                        {LEARNING_MODES.map((m) => <option key={m}>{m}</option>)}
                      </select>
                      <button className="btn-primary" onClick={() => sendMessage()} disabled={loading}>
                        <Send size={15} /> {loading ? 'Thinking...' : 'Send'}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}

        {/* MY DOCUMENTS */}
        {page === 'documents' && (
          <div className="workspace-body">
            <div className="container">
              <div className="btn-row" style={{ marginBottom: '16px', justifyContent: 'space-between' }}>
                <div className="btn-row">
                  <input
                    type="text"
                    placeholder="Search documents..."
                    value={docSearch}
                    onChange={(e) => setDocSearch(e.target.value)}
                  />
                  <select value={docFilter} onChange={(e) => setDocFilter(e.target.value)}>
                    <option value="ALL">All Formats</option>
                    {Array.from(new Set(docs.map((d) => d.type))).map((t) => (
                      <option key={t} value={t}>{t}</option>
                    ))}
                  </select>
                </div>
                {selectedDocs.length > 0 && (
                  <button
                    className="btn-secondary"
                    onClick={async () => {
                      for (const name of selectedDocs) {
                        await api(`/api/documents/${encodeURIComponent(name)}`, { method: 'DELETE' });
                      }
                      setSelectedDocs([]);
                      await refreshAll();
                    }}
                  >
                    <Trash2 size={15} /> Delete Selected ({selectedDocs.length})
                  </button>
                )}
              </div>

              <div className="grid-cards">
                {filteredDocs.map((d) => (
                  <div className="card" key={d.name}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
                      <input
                        type="checkbox"
                        checked={selectedDocs.includes(d.name)}
                        onChange={(e) =>
                          setSelectedDocs(e.target.checked ? [...selectedDocs, d.name] : selectedDocs.filter((x) => x !== d.name))
                        }
                      />
                      <span className="chip">{d.type}</span>
                    </div>
                    <b style={{ display: 'block', marginBottom: '4px' }}>{d.name}</b>
                    <small style={{ color: 'var(--text-muted)' }}>{d.pages} page(s) · {d.words} words</small>
                    <div className="btn-row" style={{ marginTop: '12px' }}>
                      <button className="btn-secondary" onClick={() => openReader(d.name)}>Preview</button>
                      <button
                        className="icon-btn"
                        onClick={async () => {
                          await api(`/api/documents/${encodeURIComponent(d.name)}`, { method: 'DELETE' });
                          await refreshAll();
                        }}
                      >
                        <Trash2 size={15} />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}

        {/* STUDY WORKSPACE */}
        {page === 'study' && (
          <div className="workspace-body">
            <div className="container">
              <div className="btn-row" style={{ marginBottom: '16px' }}>
                <select value={studyMode} onChange={(e) => setStudyMode(e.target.value)}>
                  <option value="Quiz">Quiz (MCQ)</option>
                  <option value="Summary">Summary</option>
                  <option value="Topics">Topics</option>
                  <option value="Flashcards">Flashcards</option>
                  <option value="TrueFalse">True / False</option>
                  <option value="FillBlanks">Fill in the Blanks</option>
                  <option value="Glossary">Glossary</option>
                  <option value="Formulas">Formulas</option>
                  <option value="ImportantQuestions">Important Questions</option>
                  <option value="RevisionPlan">Revision Plan</option>
                </select>
                <button className="btn-primary" onClick={runStudyTool} disabled={loading}>
                  <Brain size={16} /> {loading ? 'Generating...' : 'Generate'}
                </button>
              </div>

              <div className="chips" style={{ borderRadius: '12px', marginBottom: '18px' }}>
                <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>Select Documents:</span>
                {docs.map((d) => (
                  <label key={d.name} className="chip" style={{ cursor: 'pointer' }}>
                    <input
                      type="checkbox"
                      checked={studyDocs.includes(d.name)}
                      onChange={(e) =>
                        setStudyDocs(e.target.checked ? [...studyDocs, d.name] : studyDocs.filter((x) => x !== d.name))
                      }
                    />
                    {d.name}
                  </label>
                ))}
              </div>

              {studyResult && studyResult.mode === 'Flashcards' && (
                <div className="grid-cards">
                  {(studyResult.result || []).map((c, i) => (
                    <div
                      key={i}
                      className="flashcard"
                      onClick={() => setFlippedCards({ ...flippedCards, [i]: !flippedCards[i] })}
                    >
                      <small style={{ color: 'var(--accent)', marginBottom: '6px' }}>
                        {flippedCards[i] ? 'Answer (click to flip)' : 'Question (click to flip)'}
                      </small>
                      <div>{flippedCards[i] ? c.back : c.front}</div>
                    </div>
                  ))}
                </div>
              )}

              {studyResult && studyResult.mode === 'Quiz' && (
                <div>
                  {(studyResult.result || []).map((q, i) => (
                    <div className="card" key={i} style={{ marginBottom: '12px' }}>
                      <b>Q{i + 1}. {q.question}</b>
                      <div className="btn-row" style={{ marginTop: '10px' }}>
                        {(q.options || []).map((opt) => (
                          <button
                            key={opt}
                            className="btn-secondary"
                            style={{
                              borderColor: quizAnswers[i] === opt ? 'var(--accent)' : undefined,
                              background: quizSubmitted && opt === q.answer ? 'rgba(16,185,129,0.2)' : undefined,
                            }}
                            onClick={() => !quizSubmitted && setQuizAnswers({ ...quizAnswers, [i]: opt })}
                          >
                            {opt}
                          </button>
                        ))}
                      </div>
                      {quizSubmitted && <p style={{ fontSize: '13px', color: 'var(--text-muted)', marginTop: '8px' }}>{q.explanation}</p>}
                    </div>
                  ))}
                  <button className="btn-primary" onClick={() => setQuizSubmitted(true)}>Submit Quiz</button>
                </div>
              )}

              {studyResult && studyResult.mode === 'Summary' && (
                <div className="card">
                  <h3>Summary</h3>
                  <p style={{ lineHeight: 1.6 }}>{studyResult.result?.summary}</p>
                </div>
              )}

              {studyResult && !['Flashcards', 'Quiz', 'Summary'].includes(studyResult.mode) && Array.isArray(studyResult.result) && (
                <div className="grid-cards">
                  {studyResult.result.map((item, i) => (
                    <div className="card" key={i}>
                      {typeof item === 'string' ? (
                        <div>{item}</div>
                      ) : (
                        <>
                          <b>{item.statement || item.question || item.term || item.document || `Item ${i + 1}`}</b>
                          <p style={{ color: 'var(--text-muted)', fontSize: '13px' }}>
                            {item.explanation || item.answer?.toString() || item.definition || item.activity || item.marks}
                          </p>
                        </>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}

        {/* SMART NOTES */}
        {page === 'notes' && (
          <div className="workspace-body">
            <div className="container">
              <h3>Smart Study Notes (Auto-saved)</h3>
              <textarea
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                placeholder="Write or save AI explanations here..."
                style={{
                  width: '100%', minHeight: '380px', padding: '16px', borderRadius: '14px',
                  background: 'var(--surface)', color: 'var(--text)', border: '1px solid var(--border)',
                  fontFamily: 'inherit', fontSize: '14px', lineHeight: 1.6,
                }}
              />
            </div>
          </div>
        )}
      </div>

      {/* GLOBAL SEARCH MODAL (Ctrl+K) */}
      {globalOpen && (
        <div className="modal-backdrop" onClick={() => setGlobalOpen(false)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '12px' }}>
              <b>Global Search</b>
              <button className="icon-btn" onClick={() => setGlobalOpen(false)}><X size={16} /></button>
            </div>
            <input
              type="text"
              autoFocus
              placeholder="Search conversations, documents..."
              value={globalQuery}
              onChange={(e) => setGlobalQuery(e.target.value)}
              style={{ width: '100%', marginBottom: '14px' }}
            />
            <div style={{ maxHeight: '280px', overflowY: 'auto' }}>
              {conversations
                .filter((c) => c.title.toLowerCase().includes(globalQuery.toLowerCase()))
                .slice(0, 5)
                .map((c) => (
                  <div key={c.id} className="chat-item" onClick={() => { openConversation(c.id); setGlobalOpen(false); }}>
                    <span>💬 {c.title}</span>
                  </div>
                ))}
              {docs
                .filter((d) => d.name.toLowerCase().includes(globalQuery.toLowerCase()))
                .slice(0, 5)
                .map((d) => (
                  <div key={d.name} className="chat-item" onClick={() => { openReader(d.name); setGlobalOpen(false); }}>
                    <span>📄 {d.name}</span>
                  </div>
                ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

createRoot(document.getElementById('root')).render(<App />);
