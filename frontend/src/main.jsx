import React, { useEffect, useMemo, useRef, useState, lazy, Suspense } from 'react';
import { createRoot } from 'react-dom/client';
import {
  BookOpen, Home, MessageSquare, Files, Brain, Sparkles, Plus, Search, Sun, Moon,
  PanelLeftClose, PanelLeftOpen, Pin, Archive, Trash2, Send, Paperclip, Copy, Check,
  Columns, FileText, Menu, X, Edit3, StickyNote, Calendar, Layers, HelpCircle
} from 'lucide-react';
import './styles.css';
const StudyAnswer = lazy(() => import('./StudyAnswer.jsx'));

const API = import.meta.env.VITE_API_URL || '';

async function api(path, options = {}) {
  const r = await fetch(`${API}${path}`, { ...options, signal: options.signal || AbortSignal.timeout(120000) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : (r.status === 422 ? 'Please check the input length and required fields.' : 'Request failed (HTTP ' + r.status + '). Please retry.'));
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
  'Beginner', 'Intermediate', 'Advanced', 'Short and Simple',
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
  const [aiConfigured, setAiConfigured] = useState(false);
  const [allowAI, setAllowAI] = useState(false);
  const [knowledgeMode, setKnowledgeMode] = useState('pdf_general');
  const [explanationMode, setExplanationMode] = useState('Detailed Learning');
  const [notice, setNotice] = useState('');
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [jobId, setJobId] = useState(null);
  const [jobStatus, setJobStatus] = useState(null);
  const [limits, setLimits] = useState({});
  const uploadBusy = useRef(false);
  const [evaluationQuestion, setEvaluationQuestion] = useState('');
  const [evaluationAnswer, setEvaluationAnswer] = useState('');
  const [evaluation, setEvaluation] = useState(null);
  const [quizCount, setQuizCount] = useState(10);
  const [summaryLength, setSummaryLength] = useState('medium');
  const [trackProgress, setTrackProgress] = useState(() => localStorage.getItem('ikrls_track_progress') === 'yes');
  const [progress, setProgress] = useState(() => {
    try { return localStorage.getItem('ikrls_track_progress') === 'yes' ? JSON.parse(localStorage.getItem('ikrls_progress') || '[]') : []; }
    catch { return []; }
  });
  const [reviews, setReviews] = useState({});
  const [reviewTick, setReviewTick] = useState(0);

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
    localStorage.setItem('ikrls_track_progress', trackProgress ? 'yes' : 'no');
    if (trackProgress) localStorage.setItem('ikrls_progress', JSON.stringify(progress.slice(-100)));
    else localStorage.removeItem('ikrls_progress');
  }, [trackProgress, progress]);
  useEffect(() => {
    if (page !== 'study') return undefined;
    const id = setInterval(() => setReviewTick(x => x + 1), 1000);
    return () => clearInterval(id);
  }, [page]);
  const toggleConsent = async (checked) => {
    setAllowAI(checked);
    try {
      await api('/api/settings/consent', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ allow_external_ai: checked }),
      });
    } catch (e) {
      setAllowAI(!checked);
      setError('Could not save AI consent: ' + e.message);
    }
  };
  const externalConsent = <label className="ai-consent">
    <input type="checkbox" checked={allowAI} disabled={!aiConfigured || loading} onChange={e => toggleConsent(e.target.checked)} />
    {aiConfigured ? 'Allow AI provider to receive questions, selected excerpts & scanned notes (saved for this workspace)' : 'AI provider not configured — evidence-only mode'}
  </label>;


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
    // Initialize the guest session before starting parallel reads.
    api('/api/capabilities').then(async c => {
      setAiConfigured(c.ai_tutor_configured === true);
      setLimits(c.limits || {});
      if (typeof c.external_ai_consent === 'boolean') setAllowAI(c.external_ai_consent);
      await refreshAll();
      if (c.background_uploads) {
        const jobs = await api('/api/upload/jobs');
        const current = jobs.find(j => ['receiving','queued','processing','indexing'].includes(j.state));
        if (current) { uploadBusy.current = true; setUploading(true); setJobId(current.id); setJobStatus(current); }
      }
    }).catch(e => setError('Workspace could not initialize: ' + e.message));
    api('/api/health').then((health) => setGuestMode(health.guest === true)).catch(() => {});
  }, []);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [activeConv?.messages?.length]);

  const startNewChat = async (initialDocs = []) => {
    if (loading) return;
    setError('');
    try {
      const conv = await api('/api/conversations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 'New Study Chat', mode: explanationMode, attached_docs: initialDocs.length ? initialDocs : docs.map(d => d.name) }),
      });
      setConversations((prev) => [conv, ...prev]);
      setActiveConv(conv);
      setExplanationMode(conv.mode);
      setPage('chat');
      setMobileOpen(false);
    } catch (e) {
      setError(e.message);
    }
  };

  const openConversation = async (cid) => {
    if (loading) return;
    setError('');
    try {
      const conv = await api(`/api/conversations/${cid}`);
      setActiveConv(conv);
      setExplanationMode(conv.mode);
      setPage('chat');
      setMobileOpen(false);
    } catch (e) {
      setError(e.message);
    }
  };

  const updateConv = async (cid, patch) => {
    if (loading) return;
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
    if (loading) return;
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
    if (q.length > 2000) { setError('Questions are limited to 2,000 characters.'); setLoading(false); return; }
    try {
      let conv = activeConv;
      if (!conv) {
        conv = await api('/api/conversations', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ title: 'New Study Chat', mode: explanationMode, attached_docs: docs.map(d => d.name) }),
        });
        setActiveConv(conv);
        setConversations(prev => [conv, ...prev]);
      }
      const updated = await api(`/api/conversations/${conv.id}/messages`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: q, k: 8, mode: explanationMode, knowledge_mode: knowledgeMode, allow_external_ai: allowAI }),
      });
      setActiveConv(updated);
      if (updated.provider_error_type) setNotice("AI provider unavailable · showing evidence preview, not a generated answer.");
      if (!textOverride) setInput('');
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

  const finishUpload = async (job) => {
    const results = job.results || [];
    const failed = results.filter(r => r.status === 'error');
    const partial = results.filter(r => r.status === 'partial');
    const indexedCount = results.filter(r => ['ok', 'partial'].includes(r.status)).length;
    const details = results.flatMap(r => {
      if (r.status === 'duplicate') return [r.name + ': already indexed as ' + r.duplicate_of];
      if (r.status === 'partial') return [r.name + ': partially indexed (' + r.indexed_pages + '/' + r.pages + ' pages)'];
      return [];
    });
    if (failed.length || job.error) setError([job.error, ...failed.map(f => f.name + ': ' + f.error)].filter(Boolean).join(' | '));
    setNotice(indexedCount + ' document(s) indexed' + (partial.length ? ' (' + partial.length + ' partial)' : '') + (job.state === 'cancelled' ? ' · Upload cancelled.' : '.') + ' ' + details.join(' · '));
    try { setDocs(await api('/api/documents')); }
    catch (e) { setError(e.message); }
  };

  useEffect(() => {
    if (!jobId) return;
    let stopped = false, timer, failures = 0;
    const started = Date.now();
    const poll = async () => {
      try {
        const job = await api('/api/upload/jobs/' + jobId, {signal: AbortSignal.timeout(15000)});
        if (stopped) return;
        failures = 0;
        setJobStatus(job);
        if (['completed','failed','cancelled'].includes(job.state)) {
          await finishUpload(job);
          if (!stopped) { setJobId(null); setUploading(false); uploadBusy.current = false; }
          return;
        }
        if (Date.now() - started > 30 * 60 * 1000) throw new Error('Processing still active. Refresh to reconnect to the job.');
        timer = setTimeout(poll, job.state === 'queued' ? 3000 : 1500);
      } catch (e) {
        if (stopped) return;
        if (++failures < 4 && Date.now() - started < 30 * 60 * 1000) timer = setTimeout(poll, failures * 3000);
        else { setError('Unable to check upload status. Refresh to reconnect. ' + e.message); setJobId(null); setUploading(false); uploadBusy.current = false; }
      }
    };
    poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [jobId]);

  const cancelUpload = async () => {
    if (!jobId) return;
    try {
      await api('/api/upload/jobs/' + jobId, {method:'DELETE'});
      setNotice('Cancellation requested. The current file will finish safely.');
    } catch (e) { setError(e.message); }
  };

  const uploadFiles = async (e) => {
    const files = [...(e.dataTransfer?.files || e.target?.files || [])];
    if (e.target?.type === 'file') e.target.value = '';
    if (!files.length || uploadBusy.current) return;
    if (limits.max_upload_batch && files.length > limits.max_upload_batch) {
      setError('Choose up to ' + limits.max_upload_batch + ' files per batch; upload more after this batch.');
      return;
    }
    if (limits.max_file_mb && files.some(f => f.size > limits.max_file_mb * 1024 * 1024)) {
      setError('A file exceeds the server’s ' + limits.max_file_mb + ' MB resource limit.'); return;
    }
    if (limits.max_request_mb && files.reduce((sum, f) => sum + f.size, 0) > (limits.max_request_mb - 2) * 1024 * 1024) {
      setError('This batch exceeds the transport safety budget. Upload fewer files per batch.'); return;
    }
    uploadBusy.current = true; setUploading(true); setJobStatus(null); setNotice(''); setError('');
    try {
      const fd = new FormData();
      files.forEach(f => fd.append('files', f));
      const res = await api('/api/upload/jobs?allow_external_ai=' + allowAI, { method: 'POST', body: fd });
      setJobId(res.id); setJobStatus(res);
    } catch (err) {
      setError('Upload could not be queued: ' + err.message);
      setUploading(false); uploadBusy.current = false;
    }
  };

  const regenerate = async () => {
    if (!activeConv || loading) return;
    setLoading(true); setError('');
    try {
      const res = await api(`/api/conversations/${activeConv.id}/regenerate`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({knowledge_mode: knowledgeMode, allow_external_ai: allowAI})
      });
      setActiveConv(res);
      setConversations(prev => prev.map(c => c.id === res.id ? res : c));
    } catch(e) { setError(e.message); }
    finally { setLoading(false); }
  };

  const resetWorkspace = async () => {
    if (loading || uploading || !window.confirm('Delete all documents and chats from this workspace? Browser notes and progress are separate.')) return;
    try {
      await api('/api/workspace', {method:'DELETE'});
      setActiveConv(null); setPreviewDoc(null); setStudyResult(null); setStudyDocs([]); setSelectedDocs([]);
      setEvaluation(null); await refreshAll(); setNotice('Workspace cleared.');
    } catch(e) {setError(e.message);}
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
    setReviews({});
    setEvaluation(null);
    try {
      if (studyMode === 'Evaluate') {
        const res = await api('/api/evaluate', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({documents:studyDocs,question:evaluationQuestion,user_answer:evaluationAnswer,allow_external_ai:allowAI})});
        setEvaluation(res); setStudyResult(null); return;
      }
      const res = await api('/api/learning', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ documents: studyDocs, mode: studyMode, quiz_count: Number(quizCount), length: summaryLength, allow_external_ai: allowAI }),
      });
      setStudyResult(res);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  const sourceList = (sources) => (sources || []).length > 0 && <div className="source-list">
    {sources.map((source, i) => <details className="source-detail" key={source.citation_id || i}>
      <summary>{source.citation_id ? '[' + source.citation_id + '] ' : ''}{source.source} · {/\.pdf$/i.test(source.source) && source.page ? 'Page ' + source.page + (source.section && source.section !== 'Page ' + source.page ? ' · ' + source.section : '') : (source.section || 'Page ' + source.page)}</summary>
      <p>{source.quote || source.text}</p>
      {docs.some(d => d.name === source.source) && <button className="btn-secondary" onClick={() => openReader(source.source)}>Open document</button>}
    </details>)}
  </div>;
  const quizTotal = studyResult?.mode === 'Quiz' ? studyResult.result.length : 0;
  const quizCorrect = quizTotal ? studyResult.result.filter((q,i) => quizAnswers[i] === q.answer).length : 0;
  const submitQuiz = () => {
    if (quizSubmitted || !quizTotal) return;
    setQuizSubmitted(true);
    if (trackProgress) setProgress(prev => [...prev, {date: Date.now(), correct: quizCorrect, total: quizTotal}].slice(-100));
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
              accept={limits.supported_extensions?.join(",") || undefined}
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

        {error && <div className="banner-err" role="alert">{error}<button className="icon-btn" aria-label="Dismiss error" onClick={() => setError('')}><X size={14}/></button></div>}
        {notice && <div className="banner-notice" role="status">{notice}<button className="icon-btn" aria-label="Dismiss notice" onClick={() => setNotice('')}><X size={14}/></button></div>}
        {uploading && <div className="status-strip upload-status" role="status"><span className="spinner"/>
          <span>{!jobStatus ? 'Sending files…' : jobStatus.state === 'queued' ? 'Files received · waiting for a processing slot' :
            (jobStatus.progress?.filename || 'Processing files') + ' · ' + (jobStatus.progress?.stage || jobStatus.state) +
            (jobStatus.progress?.page ? ' · page ' + jobStatus.progress.page + '/' + jobStatus.progress.total_pages : '') +
            (jobStatus.files ? ' · ' + jobStatus.completed_files + '/' + jobStatus.files.length + ' files finished' : '')}</span>
          {jobId && <button className="btn-secondary" onClick={cancelUpload}>Cancel</button>}</div>}
        {guestMode && (
          <div role="note" style={{ padding: '8px 16px', color: 'var(--text-muted)', fontSize: '0.85rem' }}>
            Free guest workspace · No login required. Temporary data may expire or be lost on restart. <button className="inline-action" disabled={uploading} onClick={resetWorkspace}>Clear workspace</button>
          </div>
        )}

        {/* HOME / DASHBOARD */}
        {page === 'home' && (
          <div className="workspace-body">
            <div className="container">
              <div className="hero-card">
                <h1>Ready to learn something new?</h1>
                <p>
                  Upload study materials, investigate concepts with traceable sources, and practice with flashcards, summaries, and quizzes.
                  {aiConfigured ? ' AI tutoring is available with your consent.' : ' Evidence preview is active until an AI provider is configured.'}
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
                      accept={limits.supported_extensions?.join(",") || undefined}
                      onChange={uploadFiles}
                    />
                  </label>
                </div>
              </div>

              <div className="upload-consent">{externalConsent}<small>Enable AI for handwriting, diagrams, and original AI answers. Local OCR remains available without consent.</small></div>
              <div className={'drop-zone ' + (dragging ? 'dragging' : '')}
                onDragOver={e => {e.preventDefault(); setDragging(true);}}
                onDragLeave={() => setDragging(false)}
                onDrop={e => {e.preventDefault(); setDragging(false); uploadFiles(e);}}>
                <FileText size={25}/><div><b>Drop study materials here</b><small>PDF, Word, slides, spreadsheets, notes and images</small></div>
                <label className="btn-secondary">Browse files<input aria-label="Upload study files" type="file" multiple hidden accept={limits.supported_extensions?.join(",") || undefined} onChange={uploadFiles}/></label>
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
                  <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>Sources: {activeConv ? (!activeConv.attached_docs?.length ? 'No documents selected' : '') : 'All current documents for new chat'}</span>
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
                        <div className="msg-bubble">{m.role === 'ai' ? <Suspense fallback={<span>Rendering response…</span>}><StudyAnswer text={m.text}/></Suspense> : m.text}</div>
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
                            {i === activeConv.messages.length - 1 && <button className="btn-secondary" disabled={loading} onClick={regenerate}>Regenerate</button>}
                            {sourceList(m.sources)}
                          </div>
                        )}
                      </div>
                    ))
                  )}
                  <div ref={chatEndRef} />
                </div>

                {loading && <div className="status-strip" role="status"><span className="spinner"/>Retrieving evidence and preparing the answer…</div>}
                <div className="composer">
                  <div className="composer-box">
                    <textarea
                      aria-label="Question for IKRLS" maxLength={2000}
                      value={input}
                      onChange={(e) => setInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && !e.shiftKey) {
                          e.preventDefault();
                          sendMessage();
                        }
                      }}
                      placeholder="Ask anything… (Enter to send)"
                      rows={1}
                    />
                    <div className="composer-actions">
                      <select
                        aria-label="Explanation mode" value={explanationMode}
                        onChange={(e) => {setExplanationMode(e.target.value); if (activeConv) updateConv(activeConv.id, { mode: e.target.value });}}
                      >
                        {LEARNING_MODES.map((m) => <option key={m}>{m}</option>)}
                      </select>
                      <select aria-label="Knowledge mode" value={knowledgeMode} onChange={e => setKnowledgeMode(e.target.value)}>
                        <option value="general">General AI (no document context)</option>
                        <option value="pdf_general">Documents + general AI</option>
                        <option value="pdf_only">Documents only</option>
                      </select>
                      <button className="btn-primary" onClick={() => sendMessage()} disabled={loading || !input.trim()}>
                        <Send size={15} /> {loading ? 'Thinking...' : 'Send'}
                      </button>
                    </div>
                    {externalConsent}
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
                <select aria-label="Learning activity" value={studyMode} onChange={(e) => {setStudyMode(e.target.value); setStudyResult(null); setEvaluation(null);}}>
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
                  <option value="Evaluate">Evaluate my answer</option>
                </select>
                {studyMode === 'Quiz' && <label>Questions <select value={quizCount} onChange={e => setQuizCount(e.target.value)}><option>5</option><option>10</option><option>15</option><option>20</option></select></label>}
                {studyMode === 'Summary' && <select aria-label="Summary length" value={summaryLength} onChange={e=>setSummaryLength(e.target.value)}><option value="short">Short</option><option value="medium">Medium</option><option value="long">Long</option></select>}
                <button className="btn-primary" onClick={runStudyTool} disabled={loading || !studyDocs.length || (studyMode === 'Evaluate' && (!evaluationQuestion.trim() || !evaluationAnswer.trim()))}>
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

              {externalConsent}
              <div className="progress-card">
                <div><b>Learning activity</b><small>{progress.length ? progress.length + ' completed quizzes · ' + Math.round(100*progress.reduce((a,p)=>a+p.correct,0)/Math.max(1,progress.reduce((a,p)=>a+p.total,0))) + '% correct overall' : 'No recorded quiz results yet.'}</small></div>
                <label className="ai-consent"><input type="checkbox" checked={trackProgress} onChange={e => {setTrackProgress(e.target.checked); if (!e.target.checked) setProgress([]);}}/>Save quiz counts locally</label>
                <button className="btn-secondary" disabled={!progress.length} onClick={()=>setProgress([])}>Clear activity</button>
              </div>
              {studyMode === 'Evaluate' && <div className="card eval-card">
                <label>Question<textarea value={evaluationQuestion} maxLength={2000} onChange={e=>setEvaluationQuestion(e.target.value)} placeholder="What question are you answering?"/></label>
                <label>Your answer<textarea rows={6} value={evaluationAnswer} maxLength={8000} onChange={e=>setEvaluationAnswer(e.target.value)} placeholder="Write your own explanation…"/></label>
                {evaluation && <><h3>{evaluation.assessment_type === 'ungraded' ? 'Not graded' : evaluation.score+'% — '+(evaluation.assessment_type === 'ai_feedback' ? 'AI feedback' : 'Term overlap')}</h3>
                  <p>{evaluation.feedback}</p><p>Matched: {(evaluation.matched_concepts || []).join(', ') || 'None'}</p>
                  <p>Review: {(evaluation.missing_concepts || []).join(', ') || 'No missing terms identified'}</p>{sourceList(evaluation.sources)}</>}
              </div>}
              {studyResult && <p className="tool-notice" role="status">{studyResult.coverage_notice}{Array.isArray(studyResult.result) && !studyResult.result.length ? ' No suitable items extracted.' : ''}</p>}
              {studyResult && studyResult.mode === 'Flashcards' && (
                <div className="grid-cards">
                  {(studyResult.result || []).map((c, i) => (
                    <div key={i} className="flashcard">
                      <button className="flashcard-toggle" onClick={() => setFlippedCards({ ...flippedCards, [i]: !flippedCards[i] })}>
                      <small style={{ color: 'var(--accent)', marginBottom: '6px' }}>
                        {flippedCards[i] ? 'Answer (click to flip)' : 'Question (click to flip)'}
                      </small>
                      <div>{flippedCards[i] ? c.back : c.front}</div></button>
                      {flippedCards[i] && <div className="btn-row"><button className="btn-secondary" onClick={()=>{setReviews(v=>({...v,[i]:Date.now()+60_000}));setFlippedCards(v=>({...v,[i]:false}));}}>Again · 1 min</button><button className="btn-secondary" onClick={()=>{setReviews(v=>({...v,[i]:Date.now()+10*60_000}));setFlippedCards(v=>({...v,[i]:false}));}}>Got it · 10 min</button></div>}
                      {reviews[i] && <small>{reviews[i] <= Date.now() ? 'Due for review' : 'Review in '+Math.ceil((reviews[i]-Date.now())/1000)+' sec'}</small>}
                    </div>
                  ))}
                </div>
              )}

              {studyResult && studyResult.mode === 'Quiz' && (
                <div>
                  {(studyResult.result || []).map((q, i) => (
                    <div className="card" key={i} style={{ marginBottom: '12px' }}>
                      <b>Q{i + 1}. {q.question}</b> {q.difficulty && <small className="chip">{q.difficulty}</small>}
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
                  {quizSubmitted ? <div className="result-score" role="status"><b>{quizCorrect}/{quizTotal} correct</b><span>{quizTotal ? Math.round(100*quizCorrect/quizTotal) : 0}%</span></div> : <button className="btn-primary" disabled={!quizTotal || Object.keys(quizAnswers).length !== quizTotal} onClick={submitQuiz}>Submit Quiz</button>}
                </div>
              )}

              {studyResult && studyResult.mode === 'Summary' && (
                <div className="card">
                  <h3>Summary</h3>
                  <p style={{ lineHeight: 1.6 }}>{studyResult.result?.summary}</p><ul>{(studyResult.result?.key_points || []).map((p,i)=><li key={i}>{p}</li>)}</ul>
                </div>
              )}

              {studyResult && ['TrueFalse','FillBlanks'].includes(studyResult.mode) && <div className="grid-cards">
                {studyResult.result.map((q,i)=><div className="card" key={i}><b>{q.statement || q.question}</b>
                  {studyResult.mode === 'TrueFalse' ? <div className="btn-row">{['True','False'].map(opt=><button key={opt} className="btn-secondary" onClick={()=>setQuizAnswers(v=>({...v,[i]:opt}))}>{opt}</button>)}</div> : <input aria-label={'Answer '+(i+1)} type="text" value={quizAnswers[i] || ''} onChange={e=>setQuizAnswers(v=>({...v,[i]:e.target.value}))}/>}
                  <details><summary>Check answer</summary><p>{quizAnswers[i] ? ((String(q.answer).toLowerCase() === quizAnswers[i].trim().toLowerCase()) ? 'Correct. ' : 'Review this answer. ') : ''}{String(q.answer)}. {q.explanation}</p></details>
                </div>)}</div>}
              {studyResult && !['Flashcards', 'Quiz', 'Summary','TrueFalse','FillBlanks'].includes(studyResult.mode) && Array.isArray(studyResult.result) && (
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
              {studyResult && sourceList(studyResult.sources)}
            </div>
          </div>
        )}

        {/* SMART NOTES */}
        {page === 'notes' && (
          <div className="workspace-body">
            <div className="container">
              <h3>Smart Study Notes (saved in this browser)</h3><p className="tool-notice">Notes are not synced with guest storage. <button className="inline-action" onClick={()=>setNotes('')}>Clear notes</button></p>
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
