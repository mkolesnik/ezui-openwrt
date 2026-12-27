@smoke @requires_adblock
Feature: Ad blocking feeds
  Background:
    Given adblock is installed
    And I am logged in as admin

  Scenario: Adblock status card reports and global toggles save immediately
    When I open the adblock page
    Then the adblock card should show on or off with the domain count when on
    And router DNS should appear before Force Safe Search
    When I toggle router DNS and Safe Search
    Then router DNS and Safe Search should match the toggled values
    When I leave the adblock page and return
    Then the adblock page should show the saved global values consistently
    When I restore router DNS and Safe Search to their original values
    Then router DNS and Safe Search should match their original values

  Scenario: Feed groups come from the installed package
    When I open the adblock page
    Then individual block lists should be hidden while bundles are visible
    When I open the Advanced block list view
    Then built-in block lists should precede package feed families
    And recommended lists should show a gold star when marked

  Scenario: Block list selection persists after immediate changes
    When I open the adblock page
    And I toggle a built-in block list
    Then the block list choice should match UCI
    When I close Advanced and change a block-list bundle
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
    And all adblock configuration controls should be enabled again

  Scenario: Adblock allow and block lists persist
    When I open the adblock page
    And I add an allowed domain
    And I add a blocked domain
    Then both domains should be visible after reload
    When I remove both domains
    Then both domains should be gone after reload
