import React from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import 'katex/dist/katex.min.css';

// Do not render raw HTML, model-supplied images or outbound links. This avoids
// injection/tracking from untrusted documents and generated answers.
export default function StudyAnswer({ text }) {
  return <div className="markdown-answer">
    <Markdown skipHtml remarkPlugins={[remarkGfm, remarkMath]}
      rehypePlugins={[[rehypeKatex, { trust: false, strict: 'ignore', maxExpand: 1000, maxSize: 10 }]]}
      components={{
        a: ({ children }) => <span>{children}</span>,
        img: ({ alt }) => <span>{alt ? '[Image: ' + alt + ']' : '[Image omitted]'}</span>
      }}>{text || ''}</Markdown>
  </div>;
}
