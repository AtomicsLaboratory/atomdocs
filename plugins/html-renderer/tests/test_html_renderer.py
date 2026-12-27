from atomdocs_html_renderer.renderer import cell, inline


def test_untrusted_inline_content_cannot_execute():
    assert '<script>' not in inline('<script>alert(1)</script>')
    assert 'href="javascript:' not in inline('[open](javascript:alert(1))')


def test_percentage_keeps_text_and_native_meter():
    output=cell('92.00%')
    assert '92.00%' in output and 'value="92.00"' in output
    assert '<meter' not in cell('120%')
    assert '<meter' not in cell('待运行')
