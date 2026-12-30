"""后台出图：在线程里调用 batch_engine.run_batch，事件经队列交回 Tk 主线程。"""
import queue
import threading


class BatchRunner:
    """一次只运行一个批次。run 可替换（测试时注入假引擎）。"""

    def __init__(self, run=None):
        self._run = run
        self.events = queue.Queue()
        self.cancel = threading.Event()
        self.thread = None

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, config):
        if self.running:
            raise RuntimeError('已有批次正在运行。')
        self.cancel = threading.Event()
        events, cancel = self.events, self.cancel
        run = self._run

        def work():
            try:
                engine = run
                if engine is None:
                    from batch_engine import run_batch as engine
                result = engine(config, lambda event: events.put(('progress', event)), cancel)
                events.put(('complete', result))
            except Exception as error:  # 引擎的检查信息直接展示给用户
                events.put(('error', str(error) or error.__class__.__name__))

        self.thread = threading.Thread(target=work, name='parcel-batch', daemon=True)
        self.thread.start()

    def stop(self):
        self.cancel.set()

    def drain(self, limit=200):
        """取出已到达的事件（每次最多 limit 条，保持界面流畅）。"""
        items = []
        for _ in range(limit):
            try:
                items.append(self.events.get_nowait())
            except queue.Empty:
                break
        return items
