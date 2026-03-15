"""
notify.py  –  Email notifications for job completion and failure events.

Configuration comes from the '& notify' section of infile or the environment:
  VASP_NOTIFY_PASSWORD  – SMTP password (avoids storing it in infile)

Notification is best-effort: send failures log a warning but never crash
the calculation loop.
"""

from __future__ import annotations

import logging
import os
import smtplib
from email.mime.text import MIMEText

logger = logging.getLogger(__name__)


class EmailNotifier:
    """Sends plain-text email notifications via SMTP."""

    def __init__(
        self,
        smtp_server: str,
        smtp_port: int,
        sender: str,
        password: str,
        recipient: str,
    ):
        self.smtp_server = smtp_server
        self.smtp_port = smtp_port
        self.sender = sender
        self.password = password
        self.recipient = recipient

    # ------------------------------------------------------------------
    # Low-level send
    # ------------------------------------------------------------------

    def send(self, subject: str, body: str) -> None:
        """Send an email. Logs a warning on failure — never raises."""
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = self.sender
        msg["To"] = self.recipient

        try:
            if self.smtp_port == 465:
                with smtplib.SMTP_SSL(self.smtp_server, self.smtp_port, timeout=15) as smtp:
                    smtp.login(self.sender, self.password)
                    smtp.sendmail(self.sender, [self.recipient], msg.as_bytes())
            else:
                # 587 / 25 — use STARTTLS
                with smtplib.SMTP(self.smtp_server, self.smtp_port, timeout=15) as smtp:
                    smtp.starttls()
                    smtp.login(self.sender, self.password)
                    smtp.sendmail(self.sender, [self.recipient], msg.as_bytes())
            logger.info(f"[notify] Email sent: {subject!r}")
        except Exception as exc:
            logger.warning(f"[notify] Failed to send email ({subject!r}): {exc}")

    # ------------------------------------------------------------------
    # Structured event helpers (called by scheduler)
    # ------------------------------------------------------------------

    def job_completed(
        self,
        stage: str,
        defect: str,
        charge: str,
        job_id: str,
        partition: str,
        converged: bool | None,
    ) -> None:
        """Notify that a job finished successfully."""
        if stage == "relax":
            conv_str = "收敛 ✓" if converged else "未完全收敛（已重新提交）"
            detail = f"收敛状态: {conv_str}"
        else:
            detail = "计算已完成"

        subject = f"[VASP] 缺陷计算完成通知"
        body = (
            f"[VASP] ✓ {defect} / {charge} / {stage} 完成\n"
            f"{'=' * 40}\n"
            f"缺陷名称  : {defect}\n"
            f"带电量    : {charge}\n"
            f"计算阶段  : {stage}\n"
            f"状态      : 成功\n"
            f"SLURM任务 : {job_id}\n"
            f"分区      : {partition}\n"
            f"{detail}\n"
        )
        self.send(subject, body)

    def job_failed(
        self,
        stage: str,
        defect: str,
        charge: str,
        reason: str,
    ) -> None:
        """Notify that a job failed."""
        subject = f"[VASP] 缺陷计算失败通知"
        body = (
            f"[VASP] ✗ {defect} / {charge} / {stage} 失败\n"
            f"{'=' * 40}\n"
            f"缺陷名称  : {defect}\n"
            f"带电量    : {charge}\n"
            f"计算阶段  : {stage}\n"
            f"状态      : 失败\n"
            f"原因      : {reason}\n"
        )
        self.send(subject, body)

    def all_stages_done(self, stages: list[str]) -> None:
        """Notify that all requested stages have finished."""
        subject = "[VASP] 所有计算阶段完成通知"
        body = (
            f"[VASP] ✓ 所有计算阶段已完成\n"
            f"{'=' * 40}\n"
            f"已完成阶段: {', '.join(stages)}\n"
            f"所有任务均已结束，请检查 output/auto_submit.log 和 output/status.json。\n"
        )
        self.send(subject, body)


class NullNotifier:
    """Drop-in notifier that does nothing (used when email is not configured)."""

    def job_completed(self, *args, **kwargs) -> None:
        pass

    def job_failed(self, *args, **kwargs) -> None:
        pass

    def all_stages_done(self, *args, **kwargs) -> None:
        pass
