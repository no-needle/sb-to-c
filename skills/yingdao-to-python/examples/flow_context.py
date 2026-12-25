"""Each execution owns its mutable state. Subflows receive explicit, shallow arguments."""
class Context:
    def __init__(self, functions, max_depth=64):
        self.functions = dict(functions)
        self.state = {}
        self.stack = []
        self.max_depth = max_depth
        self.monitors = {}
        self.created_pages = []
        self.initial_page = None
        self.workbooks = []
        self.config = {}
        self.inclusive_end = True

    def require_config(self, name, fields):
        data = self.config.get(name)
        if not isinstance(data, dict) or any(data.get(k) is None for k in fields):
            raise ValueError(f"Missing configuration for {name}. See config-template.json")
        return {k: data[k] for k in fields}

    def variables(self, namespace="xbot_robot"):
        return self.state.setdefault(namespace, {})

    def call(self, target, inputs=None, outputs=None):
        if len(self.stack) >= self.max_depth:
            raise RecursionError("Flow depth exceeded: " + target)
        function = self.functions[target]
        self.stack.append(target)
        try:
            result = function(self, dict(inputs or {}))
            if outputs is None:
                return result
            if not outputs:
                return None
            values = [result[name] for name in outputs]
            return values[0] if len(values) == 1 else dict(zip(outputs, values))
        finally:
            self.stack.pop()
            if not self.stack:
                books, self.workbooks = self.workbooks, []
                for book in books:
                    book.close()
                monitors, self.monitors = self.monitors, {}
                for monitor in monitors.values():
                    monitor.close()
