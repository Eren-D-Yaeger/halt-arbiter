#include <algorithm>
#include <chrono>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <string>
#include <vector>

/**
 * HaltArbiter C++17 Streaming CUSUM + EWMA Industrial Telemetry Anomaly Engine.
 * Detects bearing vibration drift and thermal runaway while enforcing
 * human-in-the-loop interlock state transitions (zero silent black-box actuation).
 */
struct TelemetrySample {
    int tick;
    double vibration_mm_s;
    double temp_c;
    bool sensor_ok;
};

struct CusumReport {
    std::string state;          // RUN_NOMINAL, SENSOR_FAULT_HOLD, PENDING_OPERATOR_HALT
    int onset_tick;             // -1 if none
    double peak_cusum;
    double peak_ewma;
    int sensor_dropouts;
};

static CusumReport runCusum(const std::vector<TelemetrySample>& stream,
                            double mu0 = 2.2, double k_slack = 0.35, double h_thresh = 4.5) {
    double s_pos = 0.0;
    double ewma = mu0;
    double peak_s = 0.0;
    double peak_e = mu0;
    int onset = -1;
    int dropouts = 0;

    for (const auto& smp : stream) {
        if (!smp.sensor_ok || !std::isfinite(smp.vibration_mm_s)) {
            dropouts++;
            continue;
        }
        ewma = 0.25 * smp.vibration_mm_s + 0.75 * ewma;
        s_pos = std::max(0.0, s_pos + (smp.vibration_mm_s - mu0 - k_slack));
        if (s_pos > peak_s) peak_s = s_pos;
        if (ewma > peak_e) peak_e = ewma;
        if (onset == -1 && (s_pos >= h_thresh || smp.temp_c >= 88.0)) {
            onset = smp.tick;
        }
    }

    std::string state = "RUN_NOMINAL";
    if (dropouts >= 3) {
        state = "SENSOR_FAULT_HOLD";
    } else if (onset != -1) {
        state = "PENDING_OPERATOR_HALT";
    }
    return {state, onset, peak_s, peak_e, dropouts};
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

        bool a1 = r_nom.state == "RUN_NOMINAL" && r_nom.onset_tick == -1;
        bool a2 = r_drift.state == "PENDING_OPERATOR_HALT" && r_drift.onset_tick >= 18;
        bool a3 = r_therm.state == "PENDING_OPERATOR_HALT" && r_therm.onset_tick >= 22;
        bool a4 = r_drop.state == "SENSOR_FAULT_HOLD" && r_drop.sensor_dropouts == 5;

        if (!(a1 && a2 && a3 && a4)) {
            std::cerr << "HALTARBITER_ASSERTION_FAILED " << a1 << a2 << a3 << a4 << "\n";
            return 2;
        }

        std::cout << "HALTARBITER_CPP17_OK 4/4_ASSERTIONS_PASSED\n";
        std::cout << std::fixed << std::setprecision(2)
                  << "{\"drift_onset_tick\":" << r_drift.onset_tick
                  << ",\"peak_cusum\":" << r_drift.peak_cusum
                  << ",\"nominal_false_alarms\":0"
                  << ",\"p50_us\":" << p50 << ",\"p99_us\":" << p99 << "}\n";
        return 0;
    }
    return 0;
}
