// Pas de console supplémentaire sous Windows en version distribuée.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    astra_opus_team_lib::run()
}
