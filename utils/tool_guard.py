import functools
import traceback


def tool_guard(func):
    """
    Decorator for all tool functions. Catches any unhandled exception and
    returns a structured error dict instead of propagating the exception into
    the ADK runner, which would crash the entire pipeline.

    Also coerces common LLM type mistakes at the boundary:
    - int parameters passed as strings (e.g. start_line="62" -> 62)
    - bool parameters passed as strings (e.g. recursive="true" -> True)
    """
    import inspect
    sig = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        # Coerce string values to the annotated type for known scalar params
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        for param_name, value in bound.arguments.items():
            annotation = sig.parameters[param_name].annotation
            if annotation is inspect.Parameter.empty or value is None:
                continue
            origin = getattr(annotation, "__origin__", annotation)
            if origin is int and isinstance(value, str):
                try:
                    bound.arguments[param_name] = int(value)
                except ValueError:
                    pass
            elif origin is bool and isinstance(value, str):
                bound.arguments[param_name] = value.lower() not in ("false", "0", "no", "")

        try:
            return func(*bound.args, **bound.kwargs)
        except Exception as e:
            return {
                "status": "error",
                "tool": func.__name__,
                "exception": type(e).__name__,
                "message": str(e),
            }

    return wrapper
