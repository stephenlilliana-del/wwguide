"""Command-line entry for the local RL experiment loop."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from wwguide.rl.actions import ACTION_COUNT, SIM_ACTION_COUNT
from wwguide.rl.features import read_transitions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="鸣潮本地战斗 RL 训练器")
    sub = parser.add_subparsers(dest="command", required=True)
    train = sub.add_parser("train", help="在确定性战斗仿真器中训练 PPO")
    train.add_argument("--episodes", type=int, default=120)
    train.add_argument("--rollout-steps", type=int, default=256)
    train.add_argument("--seed", type=int, default=7)
    train.add_argument("--device", default="cpu")
    train.add_argument("--output", default="models/combat_ppo.pt")
    train.add_argument("--log", action="store_true")
    evaluate = sub.add_parser("evaluate", help="评估已训练模型")
    evaluate.add_argument("model")
    evaluate.add_argument("--episodes", type=int, default=20)
    evaluate.add_argument("--device", default="cpu")
    live_train = sub.add_parser(
        "live-train", help="从真实画面录制 JSONL 离线训练 21 维实时策略")
    live_train.add_argument("recordings", nargs="+")
    live_train.add_argument("--epochs", type=int, default=40)
    live_train.add_argument("--batch-size", type=int, default=64)
    live_train.add_argument("--hidden-size", type=int, default=64)
    live_train.add_argument("--seed", type=int, default=7)
    live_train.add_argument(
        "--validation-fraction", type=float, default=0.2,
        help="按整段录制会话留出的验证集比例（0~0.5）")
    live_train.add_argument(
        "--allow-hint", action="store_true",
        help="也纳入未验证的提示步骤（默认只用真人/脚本已执行动作）")
    live_train.add_argument(
        "--team", default="",
        help="只训练指定阵容，按队伍顺序用逗号分隔，例如 jinhsi,sanhua,verina")
    live_train.add_argument(
        "--confidence-threshold", type=float, default=0.65,
        help="验证报告里低置信度的阈值（0~1）")
    live_train.add_argument("--output", help="实际训练必填；干跑不使用输出文件")
    live_train.add_argument("--dry-run", action="store_true",
                            help="只报告筛选与留出；不训练或保存；旧文件分组不证明来源独立")
    live_train.add_argument("--action-count", type=int, choices=(SIM_ACTION_COUNT, ACTION_COUNT),
                            default=ACTION_COUNT, help="动作维度：当前完整动作或旧 8 动作")
    live_inspect = sub.add_parser(
        "inspect-record", help="查看实时录制文件的样本数与动作分布")
    live_inspect.add_argument("recordings", nargs="+")
    live_eval = sub.add_parser(
        "live-evaluate", help="在一份录制上评估 21 维实时策略")
    live_eval.add_argument("model")
    live_eval.add_argument("recording")
    live_eval.add_argument(
        "--allow-hint", action="store_true",
        help="也评估未验证的提示步骤（默认只评估已执行动作）")
    live_eval.add_argument(
        "--team", default="",
        help="只评估指定阵容，按队伍顺序用逗号分隔")
    live_eval.add_argument(
        "--confidence-threshold", type=float, default=0.65,
        help="低置信度的阈值（0~1）")
    live_export = sub.add_parser(
        "live-export", help="把实时模型导出为便携包可用的 NPZ")
    live_export.add_argument("model")
    live_export.add_argument("output")
    video_index = sub.add_parser(
        "video-index", help="为已授权的本地实战视频建立视觉索引与弱相位标签")
    video_index.add_argument("manifest")
    video_index.add_argument("output")
    video_index.add_argument("--sample-fps", type=float, default=1.0)
    video_index.add_argument("--max-frames", type=int, default=600)
    video_index.add_argument("--diverse", type=int, default=30)
    video_index.add_argument("--allow-unverified", action="store_true")
    video_inspect = sub.add_parser(
        "video-inspect", help="查看视频视觉索引摘要")
    video_inspect.add_argument("index", help="index.json 或索引目录")
    video_inspect.add_argument("--hud-sequences", metavar="NPZ", help="同时只读检查 HUD 时序")
    video_candidates = sub.add_parser(
        "video-candidates", help="把活动度峰值扩展成可回跳的候选战斗片段")
    video_candidates.add_argument("index")
    video_candidates.add_argument("output")
    video_candidates.add_argument("--pad-seconds", type=float, default=2.0)
    video_candidates.add_argument("--merge-gap", type=float, default=1.0)
    video_candidates.add_argument("--max-per-clip", type=int, default=40)
    video_train = sub.add_parser(
        "video-train", help="用时间对比样本训练轻量视觉编码器")
    video_train.add_argument("index")
    video_train.add_argument("--output", default="models/visual_encoder.npz")
    video_train.add_argument("--embedding-dim", type=int, default=32)
    video_train.add_argument("--epochs", type=int, default=40)
    video_train.add_argument("--batch-size", type=int, default=128)
    video_train.add_argument("--learning-rate", type=float, default=0.02)
    video_train.add_argument("--seed", type=int, default=7)
    video_train.add_argument("--validation-fraction", type=float, default=0.2)
    video_evaluate = sub.add_parser(
        "video-evaluate", help="评估视觉编码器的时间检索能力")
    video_evaluate.add_argument("model")
    video_evaluate.add_argument("index")
    video_encode = sub.add_parser(
        "video-encode", help="用视觉编码器生成下游训练用嵌入")
    video_encode.add_argument("model")
    video_encode.add_argument("index")
    video_encode.add_argument("output")
    video_hud = sub.add_parser(
        "video-hud", help="从授权录像提取本地 21 维 HUD 观测（不含按键标签）")
    video_hud.add_argument("manifest")
    video_hud.add_argument("output")
    video_hud.add_argument("--sample-fps", type=float, default=4.0)
    video_hud.add_argument("--max-frames", type=int, default=2000)
    video_hud.add_argument("--allow-unverified", action="store_true")
    video_audit = sub.add_parser(
        "video-hud-audit", help="审计 HUD 观测的覆盖率、可见性和状态多样性")
    video_audit.add_argument("observations")
    video_sequence = sub.add_parser(
        "video-hud-sequences", help="把 HUD 观测转成相邻帧时序特征（无动作标签）")
    video_sequence.add_argument("observations")
    video_sequence.add_argument("--output", default="")
    video_world = sub.add_parser(
        "video-hud-world-train", help="训练无标签 HUD 下一状态预测器")
    video_world.add_argument("sequences")
    video_world.add_argument("output")
    video_world.add_argument("--epochs", type=int, default=40)
    video_world.add_argument("--learning-rate", type=float, default=0.02)
    video_world.add_argument("--seed", type=int, default=7)
    video_world.add_argument("--validation-fraction", type=float, default=0.2)
    video_world_eval = sub.add_parser(
        "video-hud-world-errors", help="按下一状态预测误差列出需复核的帧")
    video_world_eval.add_argument("sequences")
    video_world_eval.add_argument("model")
    video_states = sub.add_parser(
        "video-hud-states", help="把无标签 HUD 观测聚成状态地图与转移摘要")
    video_states.add_argument("observations")
    video_states.add_argument("output")
    video_states.add_argument("--clusters", type=int, default=8)
    video_states.add_argument("--iterations", type=int, default=20)
    video_states.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    if args.command == "train":
        from wwguide.rl.ppo import PPOConfig, PPOTrainer
        from wwguide.rl.sim import CombatEnv
        config = PPOConfig(
            episodes=max(1, args.episodes),
            rollout_steps=max(32, args.rollout_steps),
            seed=args.seed,
        )
        trainer = PPOTrainer(CombatEnv(seed=args.seed), config, device=args.device)
        result = trainer.train(log=args.log)
        path = trainer.save(args.output, result)
        result.model_path = str(path)
        print(json.dumps(result.__dict__, ensure_ascii=False, indent=2))
        return 0
    if args.command == "live-train":
        import math
        if not args.dry_run and args.output is None:
            live_train.error("实际训练必须显式指定 --output；只查看请用 --dry-run")
        threshold = float(args.confidence_threshold)
        if not math.isfinite(threshold) or not 0.0 <= threshold <= 1.0:
            live_train.error("--confidence-threshold 必须在 0 到 1 之间")
        if not math.isfinite(args.validation_fraction):
            live_train.error("--validation-fraction 必须是有限数值")
        team = [item.strip() for item in args.team.split(",") if item.strip()]
        filters = dict(validation_fraction=args.validation_fraction,
                       allow_hint=bool(args.allow_hint), team_ids=team or None)
        if args.dry_run:
            from wwguide.rl.live_data import preview_live_training

            try:
                report = preview_live_training(
                    args.recordings, seed=args.seed, action_count=args.action_count, **filters)
            except ValueError as exc:
                print(json.dumps({"dry_run": True, "status": "input_error", "message": str(exc)},
                                 ensure_ascii=False, indent=2))
                return 2
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        from wwguide.rl.live import LivePolicyConfig, LivePolicyTrainer

        config = LivePolicyConfig(
            epochs=max(1, args.epochs),
            batch_size=max(1, args.batch_size),
            hidden_size=max(8, args.hidden_size),
            seed=args.seed,
            action_count=args.action_count,
            confidence_threshold=threshold,
        )
        trainer = LivePolicyTrainer(config)
        result = trainer.train(args.recordings, **filters)
        path = trainer.save(args.output, result)
        result.model_path = str(path)
        print(json.dumps(result.__dict__, ensure_ascii=False, indent=2))
        return 0
    if args.command == "inspect-record":
        from wwguide.rl.live_data import summarize_recording

        try:
            reports = [summarize_recording(path) for path in args.recordings]
        except (OSError, ValueError) as exc:
            live_inspect.error(str(exc))
        print(json.dumps(reports, ensure_ascii=False, indent=2))
        return 0
    if args.command == "live-evaluate":
        from wwguide.rl.evaluation import evaluate_live_policy
        from wwguide.rl.numpy_policy import load_numpy_policy

        try:
            model = load_numpy_policy(args.model)
            rows, invalid = read_transitions(args.recording, strict=False)
            metrics = evaluate_live_policy(
                model, rows, allow_hint=args.allow_hint,
                confidence_threshold=args.confidence_threshold,
                team_ids=[item.strip() for item in args.team.split(",") if item.strip()] or None,
            )
        except (OSError, ValueError) as exc:
            live_eval.error(str(exc))
        metrics["invalid_lines"] = invalid
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
        return 0
    if args.command == "live-export":
        from wwguide.rl.numpy_policy import export_numpy_policy
        try:
            path = export_numpy_policy(args.model, args.output)
        except (OSError, ValueError) as exc:
            live_export.error(str(exc))
        print(json.dumps({"model_path": str(path)}, ensure_ascii=False))
        return 0
    if args.command == "video-index":
        from wwguide.rl.video_dataset import build_video_index
        result = build_video_index(
            args.manifest,
            args.output,
            sample_fps=max(0.1, args.sample_fps),
            max_frames_per_clip=max(1, args.max_frames),
            allow_unverified=args.allow_unverified,
            diverse_count=max(0, args.diverse),
        )
        print(json.dumps({
            "output_dir": result.output_dir,
            "feature_shape": list(result.feature_shape),
            "clips": len(result.clips),
            "failed_clips": sum(1 for row in result.clips if row.error),
            "frames": result.feature_shape[0],
            "contrastive_pairs": result.contrastive_pairs,
            "diverse_clips": result.diverse_clips,
        }, ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-inspect":
        from wwguide.rl.video_dataset import summarize_index
        print(json.dumps(summarize_index(args.index, hud_sequences=args.hud_sequences), ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-candidates":
        from wwguide.rl.video_dataset import build_candidate_clips
        print(json.dumps(
            build_candidate_clips(
                args.index, args.output,
                pad_seconds=args.pad_seconds,
                merge_gap_seconds=args.merge_gap,
                max_candidates_per_clip=args.max_per_clip),
            ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-train":
        from wwguide.rl.visual_pretrain import (VisualTrainConfig,
                                                train_visual_encoder)
        result = train_visual_encoder(
            args.index, args.output,
            VisualTrainConfig(
                embedding_dim=max(2, args.embedding_dim),
                epochs=max(1, args.epochs),
                batch_size=max(1, args.batch_size),
                learning_rate=max(1e-5, args.learning_rate),
                seed=args.seed,
                validation_fraction=max(0.0, min(0.5, args.validation_fraction)),
            ))
        print(json.dumps(result.__dict__, ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-evaluate":
        from wwguide.rl.visual_pretrain import evaluate_visual_encoder
        print(json.dumps(
            evaluate_visual_encoder(args.model, args.index),
            ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-encode":
        from wwguide.rl.visual_pretrain import encode_visual_index
        print(json.dumps(
            encode_visual_index(args.model, args.index, args.output),
            ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-hud":
        from wwguide.rl.video_dataset import build_hud_observations
        result = build_hud_observations(
            args.manifest, args.output,
            sample_fps=args.sample_fps,
            max_frames_per_clip=max(1, args.max_frames),
            allow_unverified=args.allow_unverified)
        print(json.dumps(result.__dict__, ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-hud-audit":
        from wwguide.rl.video_dataset import audit_hud_observations
        print(json.dumps(
            audit_hud_observations(args.observations),
            ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-hud-sequences":
        from wwguide.rl.video_dataset import build_hud_sequences
        print(json.dumps(
            build_hud_sequences(args.observations, args.output or None),
            ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-hud-world-train":
        from wwguide.rl.hud_world_model import (HudWorldConfig,
                                                train_hud_world_model)
        result = train_hud_world_model(
            args.sequences, args.output,
            HudWorldConfig(
                epochs=max(1, args.epochs),
                learning_rate=max(1e-5, args.learning_rate),
                seed=args.seed,
                validation_fraction=max(0.0, min(0.5, args.validation_fraction)),
            ))
        print(json.dumps(result.__dict__, ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-hud-world-errors":
        from wwguide.rl.hud_world_model import predict_hud_errors
        print(json.dumps(
            predict_hud_errors(args.sequences, args.model),
            ensure_ascii=False, indent=2))
        return 0
    if args.command == "video-hud-states":
        from wwguide.rl.hud_states import HudStateMapConfig, build_hud_state_map
        print(json.dumps(
            build_hud_state_map(
                args.observations, args.output,
                config=HudStateMapConfig(
                    clusters=max(1, args.clusters),
                    iterations=max(1, args.iterations),
                    seed=args.seed)),
            ensure_ascii=False, indent=2))
        return 0
    from wwguide.rl.ppo import PPOTrainer
    trainer = PPOTrainer.load(args.model, device=args.device)
    print(json.dumps(
        trainer.evaluate(max(1, args.episodes)), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
