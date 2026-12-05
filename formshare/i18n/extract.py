from jinja2.ext import babel_extract

# Comma-separated list of enabled Jinja2 extensions for message extraction.
JINJA_EXTENSIONS = ",".join(
    [
        "jinja2.ext.do",
        "jinja2.ext.i18n",
        "formshare.config.jinja_extensions:JSResourceExtension",
        "formshare.config.jinja_extensions:CSSResourceExtension",
        "formshare.config.jinja_extensions:ExtendThis",
        "formshare.config.jinja_extensions:PartialStartExtension",
        "formshare.config.jinja_extensions:PartialEndExtension",
    ]
)


def extract_formshare(fileobj, *args, **kwargs):
    """
    Babel extractor wrapper for FormShare templates.

    Ensures consistent extraction options (trim blocks, silence failures, and
    enable FormShare's custom Jinja extensions) before delegating to Jinja2's
    babel_extract.
    """
    options = kwargs.setdefault("options", {})

    # Use explicit defaults only if the caller didn't provide them. Jinja
    # reads every option as a string ("true", "false"): a bool here stopped
    # the extraction (2026-11-24), and so did a template with the htmx
    # partial tags while their extensions were not listed above.
    options.setdefault("trimmed", "true")
    options.setdefault("silent", "false")
    options.setdefault("extensions", JINJA_EXTENSIONS)

    return babel_extract(fileobj, *args, **kwargs)
