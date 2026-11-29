"""Etapa 9 / 9.3: envía UNA notificación real "orq prueba 9.3" con el `Notifier` de producción (tema solo de ORQ_NTFY_TOPIC; nunca se imprime).
Sin tema definido no envía nada y sale con 2. Imprime la hora (local y UTC) y el estado HTTP para que la persona confirme que le llegó."""
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from orquestador.notify import Notifier  # noqa: E402

n = Notifier()
sent = datetime.now()
th = n.send_text("orq prueba 9.3")
if th is None:
    print("ORQ_NTFY_TOPIC no está definida (o no es válida): no se envió nada.")
    sys.exit(2)
th.join(10)
print(f"enviado a las {sent:%H:%M:%S} hora local ({sent.astimezone(timezone.utc):%H:%M:%S} UTC) | estado HTTP: {n.last_status}")
sys.exit(0 if n.last_status == 200 else 1)
