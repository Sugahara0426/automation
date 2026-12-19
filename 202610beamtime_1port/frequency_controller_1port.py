# 1port専用版: RF入力はTM110側固定。測定モード・piezo軸・周波数範囲は従来どおり。
import json
import argparse
from functools import partial
import run_number
import csv
import os
import requests

import pyvisa
import matplotlib.pyplot as plt

from kafka import KafkaConsumer
import piezo_tools

import vna_tools

from tune_piezo import tune_piezo

TUNING_TOLERANCE_KHZ = 10.0

# 保存場所
# frequency_controller.py と同じ場所を基準にする
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

os.chdir(BASE_DIR)

# Kafka / VNA設定
KAFKA_SERVER = "10.105.52.103:9092"
KAFKA_TOPIC = "frequency_control"
VNA_RESOURCE = vna_tools.VNA_RESOURCE

# Slack設定
SLACK_BOT_TOKEN = ""

# 通知先Slack piezo_tuning
SLACK_CHANNEL_ID = "C0C6HTG1ZDH"

# Slack通知
def notify_slack(message):
    # Slack Botから指定チャンネルへメッセージを送信する。
    #
    # Slack通知に失敗しても
    # Frequency Controller自体は停止させない。
    if (not SLACK_BOT_TOKEN or SLACK_BOT_TOKEN == "ここに再発行したBot Tokenを入力"):
        print('WARNING: Slack Bot Token is not configured.')
        return False

    url = "https://slack.com/api/chat.postMessage"
    headers = {'Authorization': f'Bearer {SLACK_BOT_TOKEN}', 'Content-Type': 'application/json'}
    payload = {'channel': SLACK_CHANNEL_ID, 'text': message}

    try:
        response = requests.post(url, headers=headers, json=payload, timeout=5)
        result = response.json()

        if (response.status_code == 200 and result.get("ok")):
            print("Slack notification sent.")
            return True

        print('WARNING: Slack notification failed.')
        print(result)

        return False
    except Exception as e:
        print(f'WARNING: Slack notification failed: {e}')

        return False

# VNA Narrow sweep範囲 [GHz]
VNA_NARROW_RANGE = {

    "TM110": {
        "min_ghz": 1.8954,
        "max_ghz": 1.8994,
    },

    "TM210": {
        "min_ghz": 2.5639,
        "max_ghz": 2.5679,
    },
}

# Kafka Consumer
def create_consumer():
    return KafkaConsumer(
        KAFKA_TOPIC,
        bootstrap_servers=KAFKA_SERVER,
        value_deserializer=lambda m: json.loads(m.decode('utf-8')),
        auto_offset_reset="latest",
        enable_auto_commit=True,
    )

# Kafka message解析
def parse_command(message):
    if not isinstance(message, dict):
        print('ERROR: message is not dict.')
        return None

    if (message.get("command") != "tune"):
        print("Command is not 'tune'.")
        return None

    mode = message.get('mode')
    target_frequency = message.get('target_frequency')

    if mode is None:
        print('ERROR: modeがありません。')

        return None

    if target_frequency is None:
        print('ERROR: target_frequencyがありません。')

        return None

    mode = mode.upper()

    if mode not in ("TM110", "TM210"):
        print(f'ERROR: Unknown mode: {mode}')

        return None

    try:
        target_frequency = float(target_frequency)
    except (TypeError, ValueError):
        print('ERROR: target_frequencyを数値に変換できません。')

        return None

    return (mode, target_frequency)

# VNA範囲チェック
def check_target_range(mode, target_frequency):
    freq_range = VNA_NARROW_RANGE[mode]
    min_freq = freq_range['min_ghz']
    max_freq = freq_range['max_ghz']

    if (min_freq <= target_frequency <= max_freq):
        return True

    print('\n======================================')
    print('ERROR: Target frequency is outside VNA range.')
    print('======================================')
    print(f'Mode   : {mode}')
    print(f'Target : {target_frequency:.9f} GHz')
    print(f'Range  : {min_freq:.9f} - {max_freq:.9f} GHz')
    print('\nCommand rejected.')
    print('Piezo will not move.')

    return False

# VNAデータ保存 + PNG保存
def save_vna_data(znb, mode, target_frequency, tuning_index, current_frequency, run_num=None):
    # VNAを10回測定してCSVへ保存し、
    # Narrow S11の平均カーブから
    # 共鳴周波数を求めてPNGを保存する。
    #
    # Returns
    # resonance_frequency : float
    #     保存したVNAデータから求めた
    #     共鳴周波数 [GHz]
    suffix = f'{mode}_1port_input_TM110_{target_frequency:.6f}GHz_tuning{tuning_index:02d}'

    print('\n======================================')
    print(f'Saving VNA data - Tuning {tuning_index}')
    print('======================================')
    print(f'Suffix : {suffix}')

    # 10回VNA測定 + CSV保存
    summary_filename = vna_tools.measure_and_save(znb, suffix_arg=suffix, run_num=run_num)

    print('VNA data saved.')

    # 使用するNarrow mode
    if mode == "TM110":
        measurement_mode = '110_Narrow'
    elif mode == "TM210":
        measurement_mode = '210_Narrow'
    else:
        raise ValueError(f"Unknown mode: {mode}")

    # Summary CSV読み込み
    frequencies = []
    s11_amplitudes = []

    with open(summary_filename, "r") as f:
        reader = csv.DictReader(f)

        for row in reader:
            if (row["Measurement_Mode"] != measurement_mode):
                continue

            frequency_ghz = float(row['Frequency [Hz]']) / 1e9
            s11_amp = float(row['S11_Amp_Mean'])

            frequencies.append(frequency_ghz)

            s11_amplitudes.append(s11_amp)

    if not frequencies:
        raise RuntimeError(f"No data found for " f"{measurement_mode}")

    # 平均S11が最小になる周波数
    min_index = s11_amplitudes.index(min(s11_amplitudes))
    resonance_frequency = frequencies[min_index]
    resonance_amp = s11_amplitudes[min_index]
    residual_khz = (target_frequency - resonance_frequency) * 1000000.0

    print('\nSaved VNA resonance:')
    print(f'Resonance (mean S11): {resonance_frequency:.9f} GHz')
    print(f'Target    : {target_frequency:.9f} GHz')
    print(f'Residual  : {residual_khz:+.3f} kHz')

    is_final = abs(residual_khz) <= TUNING_TOLERANCE_KHZ

    # PNG作成
    plt.figure(figsize=(8, 6))

    plt.plot(frequencies, s11_amplitudes, label='S11')

    plt.axvline(target_frequency, linestyle='--', label=f'Target {target_frequency:.9f} GHz')

    plt.axvline(
        resonance_frequency,
        linestyle=":",
        label=f'Resonance (mean S11) {resonance_frequency:.9f} GHz',
    )

    plt.scatter([resonance_frequency], [resonance_amp], zorder=5)

    info_text = (
        f"Input port: TM110 (1port)\n"
        f"Mode      : {mode}\n"
        f"Tuning    : {tuning_index}\n"
        f"Resonance (trace): {current_frequency:.9f} GHz\n"
        f"Target    : {target_frequency:.9f} GHz\n"
        f"Resonance (mean S11): {resonance_frequency:.9f} GHz\n"
        f"Residual (target - mean S11): {residual_khz:+.3f} kHz"
    )

    plt.text(
        0.02,
        0.98,
        info_text,
        transform=plt.gca().transAxes,
        verticalalignment="top",
        bbox=dict(boxstyle='round', alpha=0.8),
    )

    plt.xlabel('Frequency [GHz]')

    plt.ylabel('|S11|')

    title = f"{mode} Frequency Tuning (1port: input TM110) - Tuning {tuning_index}"
    if is_final:
        title += " (Final)"
    plt.title(title)

    plt.grid()
    plt.legend()
    plt.tight_layout()

    # PNG保存
    image_suffix = "_final.png" if is_final else ".png"
    image_filename = os.path.splitext(summary_filename)[0] + image_suffix

    # CSVと対応する名前を維持し、PNGも既存ファイルを上書きしない。
    try:
        with open(image_filename, "xb") as image_file:
            plt.savefig(image_file, format="png", dpi=150)
    finally:
        plt.close()

    print(f'VNA plot saved to: {image_filename}')

    # Feedback / Final / AMPに使用する周波数
    return resonance_frequency

# Controller本体
def run_controller(atc, force_setup=False, scale=None):
    print('\n======================================')
    print('Frequency Controller')
    print('======================================')

    # VNA接続
    print('\nConnecting to VNA...')

    rm = pyvisa.ResourceManager('@py')
    znb = None
    consumer = None
    try:
        znb = vna_tools.get_vna_resource(rm, VNA_RESOURCE)

        print('Checking VNA setup...')

        if force_setup or not vna_tools.is_setup(znb):
            vna_tools.setup_vna(znb, scale=scale or "linear")
        else:
            print("VNAは設定済みなのでsetupを省略します（再設定は --setup）")
            if scale is not None:
                vna_tools.set_display_scale(znb, scale)

        print('VNA ready.')

        # Kafka接続
        print('\nConnecting to Kafka...')

        consumer = create_consumer()

        print('Kafka connected.')
        print(f'Server : {KAFKA_SERVER}')
        print(f'Topic  : {KAFKA_TOPIC}')
        print('\nWaiting for frequency command...')

        while True:
            records = consumer.poll(timeout_ms=1000)

            for _, messages in (records.items()):
                for msg in messages:
                    print('\n======================================')
                    print('Kafka message received')
                    print('======================================')
                    print(msg.value)

                    # Command解析
                    command = parse_command(msg.value)

                    if command is None:
                        print('Command skipped.')

                        continue

                    mode, target_frequency = command

                    print(f'\nMode   : {mode}')
                    print(f'Target : {target_frequency:.9f} GHz')

                    # Target範囲確認
                    if not check_target_range(mode, target_frequency):
                        print('\nWaiting for next frequency command...')

                        continue

                    # Frequency Tuning: 1指令につき1Runを確保（失敗時も番号は再利用しない）。
                    try:
                        run_num, _ = run_number.get_run_directory()
                        print(f"Run    : Run{run_num:06d}")
                        final_f0 = (
                            tune_piezo(
                                atc=atc,
                                znb=znb,
                                target_f0=target_frequency,
                                mode=mode,
                                tolerance_khz=TUNING_TOLERANCE_KHZ,
                                max_iterations=10,
                                wait_time=1.0,
                                probe_steps=10,
                                save_callback=partial(save_vna_data, run_num=run_num),
                                notify_callback=notify_slack,
                            )
                        )
                    except Exception as e:
                        print('\nERROR during frequency tuning:')
                        print(e)

                        # 予期しないエラーもSlack通知
                        notify_slack(
                            (
                                f"🚨 {mode} Frequency Controller Error\n"
                                f"Target: "
                                f"{target_frequency:.9f} GHz\n"
                                f"Error: {e}"
                            )
                        )

                        print('\nWaiting for next frequency command...')

                        continue

                    # Tuning失敗
                    if final_f0 is None:
                        print('\nFrequency tuning failed.')
                        print('\nWaiting for next frequency command...')

                        continue

                    # Tuning成功
                    residual_khz = (target_frequency - final_f0) * 1000000.0

                    print('\n======================================')
                    print('Frequency tuning finished')
                    print('======================================')
                    print(f'Target          : {target_frequency:.9f} GHz')
                    print(f'Final resonance : {final_f0:.9f} GHz')
                    print(f'Final residual  : {residual_khz:+.3f} kHz')
                    print(f'AMP frequency    : {final_f0:.9f} GHz')

                    # 将来ここでAMPへ周波数設定
                    #
                    # final_f0は
                    # 最後に保存したPNGのResonanceと同じ値
                    #
                    # set_amp_frequency(final_f0)
                    print('\nWaiting for next frequency command...')
    except KeyboardInterrupt:
        print('\nFrequency Controller stopped by user.')
    finally:
        try:
            if consumer is not None:
                print('Closing Kafka consumer...')
                consumer.close()
        finally:
            print('Closing VNA...')
            vna_tools.disconnect_vna(znb, rm)

# Main
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Kafka経由の周波数調整コントローラー")
    parser.add_argument("--setup", action="store_true", help="設定済みでもVNAを再設定する")
    parser.add_argument("--scale", type=str.lower, choices=("linear", "db", "swr"),
                        default=None, help="VNAの表示形式（設定済みなら表示のみ変更）")
    args = parser.parse_args()
    print('\n======================================')
    print('Starting Frequency Controller')
    print('======================================')

    # Slack設定確認
    if (SLACK_BOT_TOKEN and SLACK_BOT_TOKEN != "ここに再発行したBot Tokenを入力"):
        print('Slack Bot Token : configured')
        print(f'Slack Channel   : {SLACK_CHANNEL_ID}')
    else:
        print('WARNING: Slack Bot Token is not configured.')

    # ANC350
    print('\nConnecting to ANC350...')

    atc = piezo_tools.connect_piezo()

    print('ANC350 connected.')

    try:
        run_controller(atc, force_setup=args.setup, scale=args.scale)
    finally:
        print('\nClosing ANC350...')

        piezo_tools.disconnect_piezo(atc)

        print('ANC350 closed.')
        print('Frequency Controller shutdown.')
