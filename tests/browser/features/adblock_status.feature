@smoke @requires_adblock
Feature: Ad blocking feeds
  Background:
    Given adblock is installed
    And I am logged in as admin

  Scenario: Adblock status card reports on or off
    When I open the adblock page
    Then the adblock card should show on or off with the domain count when on

  Scenario: Global toggles keep router DNS before Safe Search
    When I edit adblock global settings
    Then router DNS should appear before Force Safe Search

  Scenario: Feed groups come from the installed package
    When I open the adblock page
    And I edit adblock block lists
    Then individual block lists should be hidden while bundles are visible
    When I open the Advanced block list view
    Then built-in block lists should precede package feed families
    And recommended lists should show a gold star when marked

  Scenario: Global toggles persist after save
    When I toggle router DNS and save
    Then router DNS and Safe Search should match the toggled values after reload
    When I leave the adblock page and return
    Then the adblock page should show the saved global values consistently
    When I restore router DNS and Safe Search to their original values
    Then router DNS and Safe Search should match the original values after reload

  Scenario: Adblock edits cancel back to the saved values
    When I toggle router DNS and Safe Search without saving
    When I cancel the adblock global settings
    Then router DNS and Safe Search should match their saved values
    When I add a disposable allowed domain without saving
    When I cancel the adblock allowed list
    Then the disposable allowed domain should not be listed

  Scenario: Block list selection persists after save
    When I toggle a built-in block list and save
    Then the block list choice should match UCI
    When I close Advanced and change a block-list bundle
    Then cancelling the block-list bundle edit should restore it
    When I change the block-list bundle again and save
    Then the hidden block list choice should survive reload
    When I restore the block list choice
    Then the block list choice should match the original UCI state

  Scenario: Pausing adblock locks actions until settled
    When I open the adblock page
    And I pause ad blocking
    Then adblock controls should be disabled
    When adblock settles paused
    Then adblock controls should be enabled again
    When I resume ad blocking
    Then adblock controls should be disabled
    When adblock settles running
    Then adblock controls should be enabled again

  Scenario: Ad blocking enable toggle locks and persists
    When I open the adblock page
    And I toggle ad blocking off
    Then adblock controls should be disabled
    When adblock settles off
    Then adblock controls should be ready again
    When I reload the adblock page
    Then ad blocking should be off
    When I toggle ad blocking on
    Then adblock controls should be disabled
    When adblock settles running
    Then adblock controls should be enabled again
    When I reload the adblock page
    Then ad blocking should be on

  Scenario: Restarting ad blocking locks actions until settled
    When I open the adblock page
    And I restart ad blocking
    Then adblock controls should be disabled
    And a toast should confirm ad blocking restarted
    When adblock settles running
    Then adblock controls should be enabled again
    And all adblock edit controls should be enabled again

  Scenario: Adblock allow and block lists persist
    When I open the adblock page
    And I add an allowed domain
    And I add a blocked domain
    Then both domains should be visible after reload
    When I remove both domains
    Then both domains should be gone after reload
