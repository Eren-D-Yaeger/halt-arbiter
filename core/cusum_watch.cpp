#include <algorithm>
#include <chrono>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

/**
 * HaltArbiter C++17 Streaming Two-Sided CUSUM + EWMA Industrial Telemetry Anomaly Engine.
 * Detects bearing vibration drift (s_pos), sudden load loss (s_neg), and thermal runaway
 * while enforcing human-in-the-loop interlock state transitions (zero silent black-box actuation).
 */
struct TelemetrySample {
    int tick;
    double vibration_mm_s;
    double temp_c;
    bool sensor_ok;
};

struct CusumReport {
    std::string state;  // RUN_NOMINAL, SENSOR_FAULT_HOLD, PENDING_OPERATOR_HALT, CRITICAL_DUAL_FAULT_HOLD
    int onset_tick;     // -1 if none
    double peak_cusum_pos;
    double peak_cusum_neg;
    double peak_ewma;
    int sensor_dropouts;
};

static CusumReport runCusum(const std::vector<TelemetrySample>& stream,
                            double mu0 = 2.2, double k_slack = 0.35, double h_thresh = 4.5) {
    double s_pos = 0.0;
    double s_neg = 0.0;
    double ewma = mu0;
    double peak_pos = 0.0;
    double peak_neg = 0.0;
    double peak_e = mu0;
    int onset = -1;
    int dropouts = 0;

    constexpr double MAX_CUSUM = 1e6;
    bool has_prev_tick = false;
    int prev_tick = 0;
    for (const auto& smp : stream) {
        if (has_prev_tick && smp.tick <= prev_tick) {
            throw std::invalid_argument("Telemetry ticks must be strictly increasing");
        }
        has_prev_tick = true;
        prev_tick = smp.tick;
        if (!smp.sensor_ok || !std::isfinite(smp.vibration_mm_s) || !std::isfinite(smp.temp_c)
            || smp.vibration_mm_s < 0.0 || smp.vibration_mm_s > 500.0
            || smp.temp_c < -50.0 || smp.temp_c > 500.0) {
            dropouts++;
            continue;
        }
        ewma = 0.25 * smp.vibration_mm_s + 0.75 * ewma;
        s_pos = std::min(MAX_CUSUM, std::max(0.0, s_pos + (smp.vibration_mm_s - mu0 - k_slack)));
        s_neg = std::min(MAX_CUSUM, std::max(0.0, s_neg + (mu0 - smp.vibration_mm_s - k_slack)));
        if (s_pos > peak_pos) peak_pos = s_pos;
        if (s_neg > peak_neg) peak_neg = s_neg;
        if (ewma > peak_e) peak_e = ewma;
        if (onset == -1 && (s_pos >= h_thresh || s_neg >= h_thresh || smp.temp_c >= 88.0)) {
            onset = smp.tick;
        }
    }

    std::string state = "RUN_NOMINAL";
    if (dropouts >= 3 && onset != -1) {
        // Never let sensor dropouts mask a confirmed anomaly onset
        state = "CRITICAL_DUAL_FAULT_HOLD";
    } else if (dropouts >= 3) {
        state = "SENSOR_FAULT_HOLD";
    } else if (onset != -1) {
        state = "PENDING_OPERATOR_HALT";
    }
    return {state, onset, peak_pos, peak_neg, peak_e, dropouts};
}

static std::vector<TelemetrySample> makeScenario(const std::string& kind) {
    std::vector<TelemetrySample> v;
    for (int t = 0; t < 40; ++t) {
        double vib = 2.15 + 0.12 * std::sin(t * 0.5);
        double tmp = 54.0 + 0.8 * std::cos(t * 0.3);
        bool ok = true;
        if (kind == "bearing_drift" && t >= 18) {
            vib += (t - 17) * 0.19;
            tmp += (t - 17) * 0.9;
        } else if (kind == "thermal_spike" && t >= 22) {
            tmp += (t - 21) * 3.8;
            vib += 0.3;
        } else if (kind == "sensor_dropout" && t >= 15 && t <= 19) {
            ok = false;
        } else if (kind == "load_loss" && t >= 16) {
            vib = 0.25;  // Sudden spindle belt snap / zero-load drop
        } else if (kind == "dual_fault") {
            if (t >= 10 && t <= 13) ok = false;
            if (t >= 20) tmp += (t - 19) * 4.5;
        }
        v.push_back({t, vib, tmp, ok});
    }
    return v;
}

int main(int argc, char** argv) {
    if (argc > 1 && std::string(argv[1]) == "--bench") {
        auto drift = makeScenario("bearing_drift");
        const int runs = 1000;
        std::vector<double> us(runs);
        CusumReport r_drift;
        for (int i = 0; i < runs; ++i) {
            auto t0 = std::chrono::high_resolution_clock::now();
            r_drift = runCusum(drift);
            auto t1 = std::chrono::high_resolution_clock::now();
            us[i] = std::chrono::duration<double, std::micro>(t1 - t0).count();
        }
        std::sort(us.begin(), us.end());
        double p50 = us[runs / 2];
        double p99 = us[static_cast<int>(runs * 0.99)];

        auto r_nom = runCusum(makeScenario("nominal"));
        auto r_therm = runCusum(makeScenario("thermal_spike"));
        auto r_drop = runCusum(makeScenario("sensor_dropout"));
        auto r_loss = runCusum(makeScenario("load_loss"));
        auto r_dual = runCusum(makeScenario("dual_fault"));

        bool a1 = r_nom.state == "RUN_NOMINAL" && r_nom.onset_tick == -1;
        bool a2 = r_drift.state == "PENDING_OPERATOR_HALT" && r_drift.onset_tick >= 18;
        bool a3 = r_therm.state == "PENDING_OPERATOR_HALT" && r_therm.onset_tick >= 22;
        bool a4 = r_drop.state == "SENSOR_FAULT_HOLD" && r_drop.sensor_dropouts == 5;
        bool a5 = r_loss.state == "PENDING_OPERATOR_HALT" && r_loss.peak_cusum_neg >= 4.5;
        bool a6 = r_dual.state == "CRITICAL_DUAL_FAULT_HOLD" && r_dual.sensor_dropouts == 4 && r_dual.onset_tick >= 20;
        bool a7 = false;
        try {
            runCusum({{5, 2.2, 55.0, true}, {5, 2.2, 55.0, true}});
        } catch (const std::invalid_argument&) {
            a7 = true;
        }

        if (!(a1 && a2 && a3 && a4 && a5 && a6 && a7)) {
            std::cerr << "HALTARBITER_ASSERTION_FAILED " << a1 << a2 << a3 << a4 << a5 << a6 << a7 << "\n";
            return 2;
        }

        std::cout << "HALTARBITER_CPP17_OK 7/7_ASSERTIONS_PASSED\n";
        std::cout << std::fixed << std::setprecision(2)
                  << "{\"drift_onset_tick\":" << r_drift.onset_tick
                  << ",\"peak_cusum_pos\":" << r_drift.peak_cusum_pos
                  << ",\"peak_cusum_neg_load_loss\":" << r_loss.peak_cusum_neg
                  << ",\"nominal_false_alarms\":0"
                  << ",\"p50_us\":" << p50 << ",\"p99_us\":" << p99 << "}\n";
        return 0;
    }
    return 0;
}
