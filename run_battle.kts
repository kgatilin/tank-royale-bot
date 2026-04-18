#!/usr/bin/env kotlin

/**
 * Headless battle runner for Tank Royale.
 *
 * Usage:
 *   kotlin run_battle.kts <bot-dir-1> <bot-dir-2> [--rounds N]
 *
 * Requires: robocode-tankroyale-runner JAR on the classpath.
 *
 * Example with kotlinc:
 *   kotlinc -script run_battle.kts -cp robocode-tankroyale-runner-0.40.2.jar -- bots/kgatilin/nexus bots/vmihalev/bot
 *
 * This script uses the Runner API to:
 *   1. Start an embedded Tank Royale server
 *   2. Boot the specified bots via the booter
 *   3. Run a 1v1 battle for N rounds
 *   4. Print results as JSON to stdout
 */

@file:DependsOn("dev.robocode.tankroyale:robocode-tankroyale-runner:0.40.2")

import dev.robocode.tankroyale.runner.BattleRunner
import dev.robocode.tankroyale.runner.BattleSetup
import dev.robocode.tankroyale.runner.BotEntry
import kotlinx.serialization.json.*
import java.io.File

val botDirs = mutableListOf<String>()
var rounds = 10

var i = 0
while (i < args.size) {
    when (args[i]) {
        "--rounds" -> { rounds = args[++i].toInt() }
        else -> botDirs.add(args[i])
    }
    i++
}

require(botDirs.size >= 2) { "Need at least 2 bot directories. Usage: run_battle.kts <bot1> <bot2> [--rounds N]" }

BattleRunner.create { embeddedServer() }.use { runner ->
    val bots = botDirs.map { BotEntry.of(File(it).absolutePath) }
    val setup = BattleSetup.classic { numberOfRounds = rounds }
    val results = runner.runBattle(setup, bots)

    // Print results
    results.results.forEachIndexed { rank, r ->
        println("${rank + 1}. ${r.name} | score=${r.totalScore} | survival=${r.survival} | lastSurvivor=${r.lastSurvivorBonus} | bulletDamage=${r.bulletDamage} | ramDamage=${r.ramDamage}")
    }

    // Write JSON results
    val json = buildJsonObject {
        put("rounds", rounds)
        putJsonArray("results") {
            results.results.forEach { r ->
                addJsonObject {
                    put("rank", results.results.indexOf(r) + 1)
                    put("name", r.name)
                    put("totalScore", r.totalScore)
                    put("survival", r.survival)
                    put("lastSurvivorBonus", r.lastSurvivorBonus)
                    put("bulletDamage", r.bulletDamage)
                    put("ramDamage", r.ramDamage)
                }
            }
        }
    }
    File("battles/results/latest.json").apply {
        parentFile.mkdirs()
        writeText(json.toString())
    }
    println("\nResults written to battles/results/latest.json")
}
