import os
from jinja2 import Environment, FileSystemLoader
from weasyprint import HTML

TEMPLATE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../templates"))
jinja_env = Environment(loader=FileSystemLoader(TEMPLATE_DIR))

def render_html_to_pdf(template_path: str, context: dict) -> bytes:
    """Renders a Jinja2 HTML template and compiles it to PDF bytes."""
    template = jinja_env.get_template(template_path)
    rendered_html = template.render(**context)
    return HTML(string=rendered_html).write_pdf()
