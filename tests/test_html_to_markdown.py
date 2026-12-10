from server.html_to_markdown import html_to_markdown


def test_converts_chatgpt_codeblock_and_strips_copy_chrome():
    html = """
    <div class="markdown">
      <p>Here is <strong>Python</strong> code:</p>
      <pre>
        <div><span>python</span><button data-testid="copy-code-button">Copy code</button></div>
        <code class="language-python">print("hello")</code>
      </pre>
      <p>See <a href="https://example.com/docs(1)">Official Docs</a> and <a href="/c/123">Thread</a>.</p>
    </div>
    """
    md, sources = html_to_markdown(html, base_url="https://chatgpt.com")
    assert "**Python**" in md
    assert "```python\nprint(\"hello\")\n```" in md
    assert "Copy code" not in md
    assert "[Official Docs](https://example.com/docs%281%29)" in md
    assert sources == ["https://example.com/docs(1)", "https://chatgpt.com/c/123"]


def test_converts_tables_and_nested_lists():
    html = """
    <ul>
      <li>First<ul><li>Nested</li></ul></li>
      <li>Second</li>
    </ul>
    <table>
      <thead><tr><th>Model</th><th>Role</th></tr></thead>
      <tbody><tr><td>Gemini</td><td>Search</td></tr><tr><td>GPT</td><td>Plan|Critique</td></tr></tbody>
    </table>
    """
    md, sources = html_to_markdown(html)
    assert "- First\n  - Nested\n- Second" in md
    assert "| Model | Role |" in md
    assert r"| GPT | Plan\|Critique |" in md
    assert sources == []
